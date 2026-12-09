#!/usr/bin/env python3
"""Find security misconfigurations in infrastructure-as-code before deploy. Stdlib only, read-only, offline.

Usage: python3 iac_check.py [path ...] [--json | --sarif] [--fail-on LEVEL] [--list-rules]
  path       repo root, directory or file (default: .)
  --fail-on  lowest severity that makes the exit code 1: critical|high|medium|low|info (default: high)
  --json     machine-readable findings      --sarif   SARIF 2.1.0 for GitHub code scanning

Reads: Dockerfile*, *.dockerfile, Containerfile, docker-compose*.yml / compose*.yml, Kubernetes manifests
(YAML with apiVersion + kind, multi-document), Helm templates (best effort), Terraform *.tf, CloudFormation
YAML/JSON (best effort).
Exit codes: 0 nothing at or above --fail-on · 1 findings at or above it · 2 nothing to scan
Suppress one finding with a comment on its line or the line above: `# iac-check: ignore <rule> <reason>`
(`// iac-check: ignore ...` in Terraform; JSON has no comments, so JSON CloudFormation can't be suppressed inline).

Parser limits (a clean result is not a proof):
  YAML  block-style maps and lists, scalars, | and > blocks, one-line [a, b] / {a: b}, comments, multi-doc,
        CloudFormation short tags (!Ref, !Sub ...) read as plain strings. No anchors/aliases/merge keys,
        no tabs for indentation, no multi-line flow collections over unindented lines.
  Helm  lines that start with {{ are dropped; values containing {{ count as unknown. When a pod spec contains
        any template line, "missing setting" rules stay silent for it (the setting may be injected).
  HCL   `type "label" { ... }` blocks, `name = value` attributes (multi-line lists/maps/jsonencode), one-line
        blocks with one attribute, heredocs (kept as text, only searched for IAM wildcards). No expression
        evaluation: var.*, local.*, functions, for_each/dynamic and module inputs count as unknown and are
        skipped. Resources are correlated per directory only (no modules, no state).
It never executes or imports anything it reads, and it never prints a secret value.
"""
import argparse
import json
import os
import re
import sys

SEV = ["critical", "high", "medium", "low", "info"]
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "vendor", "__pycache__", "dist", "build",
             ".terraform", ".terragrunt-cache", ".next", ".cache", "target", ".claude"}
DB_PORTS = {3306: "MySQL", 5432: "PostgreSQL", 6379: "Redis", 27017: "MongoDB", 9200: "Elasticsearch"}
ADMIN_PORTS = {22: "SSH", 3389: "RDP", 1433: "SQL Server", 1521: "Oracle", **DB_PORTS}
OPEN_CIDRS = {"0.0.0.0/0", "::/0"}
SECRET_NAME = re.compile(r"(?i)(?:^|[_.-])(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|SECRET_?KEY|PRIVATE_?KEY"
                         r"|CLIENT_?SECRET|CREDENTIALS?)(?:$|[_.-])")
NOT_SECRET_NAME = re.compile(r"(?i)[_.-](FILE|PATH|DIR|URL|URI|NAME|TYPE|LENGTH|EXPIRY|EXPIRES|EXPIRATION|EXPIRE_IN|LIFETIME|TTL"
                             r"|TIMEOUT|DURATION|ALGORITHM|ISSUER|AUDIENCE|HEADER|ENABLED|REF|ID)$")
PUBLIC_PREFIX = ("NEXT_PUBLIC_", "VITE_", "REACT_APP_", "EXPO_PUBLIC_", "NUXT_PUBLIC_", "PUBLIC_")
PIPE_SH = re.compile(r"\b(curl|wget)\b[^\n|;]*\|\s*(sudo\s+(-\S+\s+)*)?(ba|z|da|k)?sh\b"
                     r"|\b(curl|wget)\b[^\n|;]*\|\s*(sudo\s+)?(python3?|node|perl)\b"
                     r"|\b(ba|z)?sh\s+(-c\s+)?[\"']?(<\(|\$\()\s*(curl|wget)\b")

K8S = "https://kubernetes.io/docs/concepts/security/pod-security-standards/"
TF_AWS = "https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/"
DOCKERFILE = "https://docs.docker.com/reference/dockerfile/"

# --- the rule table: id -> target, default severity, title, why, fix, reference -------------------------
RULES = {
    # Dockerfile
    "docker-root-user": ("dockerfile", "medium", "Container runs as root",
        "Without a USER the process runs as root; a container escape or a writable mount then means root on the host.",
        "RUN useradd --system --uid 10001 app   # alpine: adduser -S -u 10001 app\nUSER 10001", DOCKERFILE + "#user"),
    "docker-latest-tag": ("dockerfile", "medium", "Base image uses :latest or no tag",
        "The build silently changes when the tag moves, so you can't tell what you shipped or roll back to it.",
        "FROM node:22.12-alpine3.21   # a specific version you have tested", DOCKERFILE + "#from"),
    "docker-no-digest": ("dockerfile", "low", "Base image not pinned to a digest",
        "Tags are mutable; a digest is the only reference a registry compromise or retag can't change.",
        "FROM node:22.12-alpine3.21@sha256:<digest>   # docker buildx imagetools inspect node:22.12-alpine3.21",
        DOCKERFILE + "#from"),
    "docker-add-url": ("dockerfile", "medium", "ADD downloads a URL without a checksum",
        "Whatever the server returns goes into the image unverified.",
        "ADD --checksum=sha256:<sha256> https://example.com/tool.tar.gz /tmp/", DOCKERFILE + "#add---checksum"),
    "docker-curl-pipe-sh": ("dockerfile", "high", "Remote script piped into a shell",
        "Runs whatever the URL serves at build time, with no integrity check.",
        "RUN curl -fsSLo /tmp/install.sh https://example.com/install.sh \\\n && echo \"<sha256>  /tmp/install.sh\" | sha256sum -c - \\\n && sh /tmp/install.sh",
        DOCKERFILE + "#run"),
    "docker-secret-env": ("dockerfile", "high", "Secret passed through ENV or ARG",
        "ENV values persist in the image (docker inspect) and ARG values show in docker history.",
        "# build: docker build --secret id=npm_token,env=NPM_TOKEN .\nRUN --mount=type=secret,id=npm_token,env=NPM_TOKEN npm ci",
        "https://docs.docker.com/build/building/secrets/"),
    "docker-sudo": ("dockerfile", "medium", "sudo installed in the image",
        "Gives the runtime user a path back to root and is rarely needed in a container.",
        "# do root-only steps before USER, then drop sudo from the install list\nRUN apt-get install -y --no-install-recommends <packages-without-sudo>",
        DOCKERFILE + "#user"),
    "docker-no-healthcheck": ("dockerfile", "info", "No HEALTHCHECK",
        "Docker and compose can't tell a hung process from a healthy one (Kubernetes ignores it and uses probes).",
        "HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://localhost:8080/health || exit 1",
        DOCKERFILE + "#healthcheck"),
    # docker compose
    "compose-privileged": ("compose", "high", "privileged: true",
        "A privileged container has all capabilities and host devices; escaping to the host is trivial.",
        "privileged: false\ncap_add: [NET_BIND_SERVICE]   # only the capability you actually need",
        "https://docs.docker.com/reference/compose-file/services/"),
    "compose-host-network": ("compose", "medium", "network_mode: host",
        "The container shares the host network stack: every port it opens is on the host, no isolation.",
        "# remove network_mode: host and publish only what is needed\nports:\n  - \"127.0.0.1:8080:8080\"",
        "https://docs.docker.com/engine/network/drivers/host/"),
    "compose-docker-socket": ("compose", "high", "Docker socket mounted",
        "Access to /var/run/docker.sock is root on the host, even with :ro.",
        "# remove the docker.sock volume; if a tool needs the API, put a filtering socket proxy in front of it",
        "https://docs.docker.com/engine/security/#docker-daemon-attack-surface"),
    "compose-db-port-exposed": ("compose", "medium", "Database port published on all interfaces",
        "Published ports listen on every interface and bypass ufw, so the database is reachable from outside the host.",
        "ports:\n  - \"127.0.0.1:5432:5432\"   # or drop ports: and reach it over the compose network",
        "https://docs.docker.com/engine/network/port-publishing/"),
    "compose-plaintext-secret": ("compose", "medium", "Plaintext secret in environment",
        "The value is committed with the file and visible to anyone who can read the repo or run docker inspect.",
        "environment:\n  DB_PASSWORD: ${DB_PASSWORD:?set in .env, not committed}\n# or use compose secrets: and *_FILE variables",
        "https://docs.docker.com/compose/how-tos/use-secrets/"),
    # Kubernetes
    "k8s-privileged": ("kubernetes", "high", "Privileged container",
        "Privileged pods disable most security mechanisms (Pod Security Standards: Baseline).",
        "securityContext:\n  privileged: false", K8S),
    "k8s-privilege-escalation": ("kubernetes", "medium", "allowPrivilegeEscalation not false",
        "setuid binaries can gain more privileges than the process started with (PSS: Restricted).",
        "securityContext:\n  allowPrivilegeEscalation: false", K8S),
    "k8s-run-as-root": ("kubernetes", "medium", "Not required to run as non-root",
        "Without runAsNonRoot the container runs as whatever the image says, often root (PSS: Restricted).",
        "securityContext:\n  runAsNonRoot: true\n  runAsUser: 10001", K8S),
    "k8s-writable-rootfs": ("kubernetes", "low", "Root filesystem is writable",
        "An attacker can drop tools or modify binaries inside the container.",
        "securityContext:\n  readOnlyRootFilesystem: true\n# mount an emptyDir at /tmp if the app writes there",
        "https://kubernetes.io/docs/tasks/configure-pod-container/security-context/"),
    "k8s-host-namespace": ("kubernetes", "high", "Host network / PID / IPC namespace shared",
        "The pod can see host processes or sniff and bind host network traffic (PSS: Baseline).",
        "hostNetwork: false\nhostPID: false\nhostIPC: false", K8S),
    "k8s-host-path": ("kubernetes", "high", "hostPath volume",
        "Mounts the node's filesystem into the pod; a common container-escape path (PSS: Baseline).",
        "volumes:\n  - name: data\n    persistentVolumeClaim:\n      claimName: data   # or emptyDir: {} for scratch space", K8S),
    "k8s-dangerous-capabilities": ("kubernetes", "high", "Dangerous Linux capability added",
        "SYS_ADMIN, NET_ADMIN, SYS_PTRACE, SYS_MODULE or ALL are outside the PSS Baseline allow-list.",
        "securityContext:\n  capabilities:\n    drop: [ALL]\n    add: [NET_BIND_SERVICE]   # only if it binds a port below 1024", K8S),
    "k8s-capabilities-not-dropped": ("kubernetes", "low", "Capabilities not dropped",
        "PSS Restricted requires dropping ALL capabilities and adding back only NET_BIND_SERVICE.",
        "securityContext:\n  capabilities:\n    drop: [ALL]", K8S),
    "k8s-no-memory-limit": ("kubernetes", "medium", "No memory limit",
        "One leaking or attacked pod can exhaust node memory and get neighbours evicted (denial of service).",
        "resources:\n  requests: {cpu: 100m, memory: 128Mi}\n  limits: {memory: 256Mi}",
        "https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/"),
    "k8s-latest-tag": ("kubernetes", "medium", "Image uses :latest or no tag",
        "Nodes pull whatever the tag points to at schedule time, so replicas can run different code.",
        "image: ghcr.io/acme/api:1.4.2   # or @sha256:<digest>",
        "https://kubernetes.io/docs/concepts/containers/images/#image-names"),
    "k8s-exposed-db-service": ("kubernetes", "high", "Database port exposed by a LoadBalancer/NodePort Service",
        "Puts the database on an external IP or on every node's IP.",
        "spec:\n  type: ClusterIP   # or keep LoadBalancer with loadBalancerSourceRanges: [10.0.0.0/8]",
        "https://kubernetes.io/docs/concepts/services-networking/service/"),
    "k8s-env-secret-literal": ("kubernetes", "high", "Secret as a literal env value",
        "The value lives in git and in the pod spec, readable by anyone who can get the Deployment.",
        "env:\n  - name: DB_PASSWORD\n    valueFrom:\n      secretKeyRef: {name: db, key: password}",
        "https://kubernetes.io/docs/tasks/inject-data-application/distribute-credentials-secure/"),
    "k8s-sa-token-automount": ("kubernetes", "low", "Service account token auto-mounted",
        "Every pod gets an API token by default; if the app doesn't call the API, a compromise shouldn't hand one out.",
        "automountServiceAccountToken: false   # in the pod spec or on the ServiceAccount",
        "https://kubernetes.io/docs/tasks/configure-pod-container/configure-service-account/"),
    # Terraform / CloudFormation
    "s3-public-acl": ("terraform,cloudformation", "high", "S3 bucket ACL grants public access",
        "public-read / public-read-write lets anyone on the internet list or read (or write) the bucket.",
        "resource \"aws_s3_bucket_acl\" \"x\" {\n  bucket = aws_s3_bucket.x.id\n  acl    = \"private\"\n}",
        TF_AWS + "s3_bucket_acl"),
    "s3-public-access-block": ("terraform,cloudformation", "high", "S3 Block Public Access turned off",
        "Each flag left false (Terraform's default for omitted flags) lets public ACLs or policies take effect.",
        "resource \"aws_s3_bucket_public_access_block\" \"x\" {\n  bucket                  = aws_s3_bucket.x.id\n"
        "  block_public_acls       = true\n  block_public_policy     = true\n  ignore_public_acls      = true\n"
        "  restrict_public_buckets = true\n}", TF_AWS + "s3_bucket_public_access_block"),
    "s3-no-encryption-config": ("terraform", "info", "No explicit S3 encryption configuration",
        "S3 has encrypted new objects with SSE-S3 by default since Jan 2023; add SSE-KMS only if you need key control or audit.",
        "resource \"aws_s3_bucket_server_side_encryption_configuration\" \"x\" {\n  bucket = aws_s3_bucket.x.id\n"
        "  rule {\n    apply_server_side_encryption_by_default { sse_algorithm = \"aws:kms\" }\n  }\n}",
        "https://docs.aws.amazon.com/AmazonS3/latest/userguide/default-encryption-faq.html"),
    "sg-open-ingress": ("terraform,cloudformation", "high", "Admin or database port open to the internet",
        "0.0.0.0/0 or ::/0 on SSH, RDP or a database port is scanned and brute-forced within minutes.",
        "cidr_blocks = [\"10.0.0.0/8\"]   # your VPN/office range; for SSH prefer SSM Session Manager",
        TF_AWS + "security_group"),
    "rds-public": ("terraform,cloudformation", "high", "RDS instance publicly accessible",
        "The database gets a public IP; only its password stands between it and the internet.",
        "publicly_accessible = false", TF_AWS + "db_instance"),
    "rds-unencrypted": ("terraform,cloudformation", "medium", "RDS storage not encrypted",
        "storage_encrypted defaults to false and can only be set at creation, so fix it before the first apply.",
        "storage_encrypted = true\nkms_key_id        = aws_kms_key.db.arn   # optional, default aws/rds key otherwise",
        "https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Overview.Encryption.html"),
    "iam-wildcard": ("terraform,cloudformation", "high", "IAM policy allows Action * on Resource *",
        "Full admin: anyone who gets this identity owns the account.",
        "statement {\n  actions   = [\"s3:GetObject\"]\n  resources = [\"${aws_s3_bucket.x.arn}/*\"]\n}",
        "https://docs.aws.amazon.com/IAM/latest/UserGuide/best-practices.html"),
    "gcs-public": ("terraform", "high", "GCS bucket granted to allUsers / allAuthenticatedUsers",
        "allUsers is the whole internet; allAuthenticatedUsers is any Google account.",
        "member = \"group:data-readers@example.com\"\n# and on the bucket: public_access_prevention = \"enforced\"",
        "https://cloud.google.com/storage/docs/access-control/making-data-public"),
    "azure-blob-public": ("terraform", "high", "Azure storage allows anonymous blob access",
        "Containers can be made anonymously readable. azurerm v3/v4 default this to true when omitted (v5: false).",
        "allow_nested_items_to_be_public = false   # and container_access_type = \"private\"",
        "https://learn.microsoft.com/en-us/azure/storage/blobs/anonymous-read-access-prevent"),
    "k8s-api-public-endpoint": ("terraform", "medium", "Managed Kubernetes API endpoint open to the internet",
        "EKS defaults to a public endpoint reachable from 0.0.0.0/0; AKS is public unless private or IP-restricted.",
        "vpc_config {\n  endpoint_private_access = true\n  endpoint_public_access  = false   # or public_access_cidrs = [\"203.0.113.0/24\"]\n}",
        TF_AWS + "eks_cluster"),
    "tf-provider-credentials": ("terraform", "critical", "Hardcoded credentials in a provider block",
        "The key is in git history for good; rotate it, then read credentials from the environment or a profile.",
        "provider \"aws\" {\n  region = \"eu-west-1\"\n  # credentials from AWS_PROFILE / AWS_ACCESS_KEY_ID env vars or an IAM role\n}",
        "https://registry.terraform.io/providers/hashicorp/aws/latest/docs"),
}


# --- minimal YAML reader (subset, see module docstring) ---------------------------------------------------
class S(str):
    line = 0


class M(dict):
    line, end, at = 0, 0, None


class L(list):
    line, end = 0, 0


def mk(v, line):
    s = S(v)
    s.line = line
    return s


KEY = re.compile(r"""^(?:"([^"]*)"|'([^']*)'|([^\s'"\[\]{}#][^:'"]*?))\s*:(?:\s+(.*))?$""")
BLOCK = re.compile(r"^[|>][-+0-9]*$")


def strip_comment(s):
    q = None
    for i, ch in enumerate(s):
        if q:
            q = None if ch == q else q
        elif ch in "'\"" and (i == 0 or s[i - 1] in " \t:[{,"):
            q = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def unquote(v):
    if len(v) >= 2 and v[0] == v[-1] == '"':
        return v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    return v


def split_flow(s):
    out, depth, cur, q = [], 0, "", None
    for ch in s:
        if q:
            q = None if ch == q else q
        elif ch in "'\"":
            q = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
            continue
        cur += ch
    return [x for x in out + [cur.strip()] if x]


class Yaml:
    """Parses lines lo..hi (1-based, inclusive) of text; line numbers stay absolute."""

    def __init__(self, text, lo=1, hi=None):
        self.raw = text.splitlines()
        self.t, self.i, self.tpl = [], 0, []
        for n, line in enumerate(self.raw, 1):
            if n < lo or (hi is not None and n > hi):
                continue
            st = line.strip()
            if not st or st.startswith("#") or re.match(r"^(---|\.\.\.)(\s|$)", line):
                continue
            if st.startswith("{{"):  # Helm line: dropped; only content-injecting ones (toYaml, include ...) make things unknown
                if not re.match(r"\{\{-?\s*(/\*|(if|else|end|range|with|define)\b)", st):
                    self.tpl.append(n)
                continue
            self.t.append([n, len(line) - len(line.lstrip(" ")), st])

    def parse(self):
        return self.node(self.t[0][1]) if self.t else M()

    def is_item(self, c):
        return c == "-" or c.startswith("- ")

    def node(self, ind):
        return self.seq(ind) if self.is_item(self.t[self.i][2]) else self.map(ind)

    def map(self, ind):
        m = M()
        m.line, m.at = (self.t[self.i][0] if self.i < len(self.t) else 0), {}
        while self.i < len(self.t):
            n, ti, c = self.t[self.i]
            if ti < ind or (ti == ind and self.is_item(c)):
                break
            km = KEY.match(c) if ti == ind else None
            self.i += 1
            if km:
                key = next(g for g in km.groups()[:3] if g is not None)
                m.at[key] = n
                m[key] = self.value(km.group(4) or "", n, ind)
        m.end = self.t[self.i - 1][0] if self.i else m.line
        return m

    def seq(self, ind):
        lst = L()
        lst.line = self.t[self.i][0]
        while self.i < len(self.t):
            n, ti, c = self.t[self.i]
            if ti < ind or (ti == ind and not self.is_item(c)):
                break
            if ti > ind:
                self.i += 1
                continue
            rest = c[1:].lstrip()
            sub = ind + len(c) - len(rest)
            if not rest:
                self.i += 1
                nxt = self.t[self.i] if self.i < len(self.t) else None
                lst.append(self.node(nxt[1]) if nxt and nxt[1] > ind else mk("", n))
            elif self.is_item(rest) or (KEY.match(rest) and rest[0] not in "[{"):
                self.t[self.i] = [n, sub, rest]  # "- key: v" == a map that starts at the item's content column
                lst.append(self.node(sub))
            else:
                self.i += 1
                lst.append(self.value(rest, n, ind))
        lst.end = self.t[self.i - 1][0] if self.i else lst.line
        return lst

    def value(self, rest, n, ind):
        rest = strip_comment(rest)
        if rest[:1] in "!&":  # CloudFormation short tag or anchor before a block/flow value
            tag, _, r2 = rest.partition(" ")
            if not r2 or BLOCK.match(r2) or (r2[:1] in "[{" and not r2.startswith("{{")):
                rest = r2
        if BLOCK.match(rest):
            return self.block_scalar(n, ind)
        nxt = self.t[self.i] if self.i < len(self.t) else None
        if not rest:
            if nxt and (nxt[1] > ind or (nxt[1] == ind and self.is_item(nxt[2]))):
                return self.node(nxt[1])
            return mk("", n)
        if rest[0] in "[{" and not rest.startswith("{{"):
            closer = "]" if rest[0] == "[" else "}"
            while not rest.endswith(closer) and nxt and nxt[1] > ind:
                rest += " " + strip_comment(nxt[2])
                self.i += 1
                nxt = self.t[self.i] if self.i < len(self.t) else None
            body = split_flow(rest.strip()[1:-1])
            if closer == "]":
                out = L(mk(unquote(x), n) for x in body)
            else:
                out = M()
                out.at = {}
                for x in body:
                    k, _, v = x.partition(":")
                    out[unquote(k.strip())] = mk(unquote(v.strip()), n)
                    out.at[unquote(k.strip())] = n
            out.line = out.end = n
            return out
        val = rest
        while nxt and nxt[1] > ind and not (val[:1] in "'\"" and len(val) > 1 and val[-1] == val[0]):
            val += " " + nxt[2]  # plain or quoted scalar continued on more-indented lines
            self.i += 1
            nxt = self.t[self.i] if self.i < len(self.t) else None
        return mk(unquote(val), n)

    def block_scalar(self, n, ind):
        lines, j = [], n
        while j < len(self.raw) and (not self.raw[j].strip() or len(self.raw[j]) - len(self.raw[j].lstrip(" ")) > ind):
            lines.append(self.raw[j])
            j += 1
        while lines and not lines[-1].strip():
            lines.pop()
        first = next((k for k, x in enumerate(lines) if x.strip()), 0)
        body = lines[first:]
        cut = min((len(x) - len(x.lstrip(" ")) for x in body if x.strip()), default=0)
        while self.i < len(self.t) and self.t[self.i][0] <= n + len(lines):
            self.i += 1
        return mk("\n".join(x[cut:] for x in body), n + 1 + first)


def yaml_docs(text):
    """Yield (doc, template_lines) for every document of a multi-document YAML file."""
    lines = text.splitlines()
    cuts = [i + 1 for i, x in enumerate(lines) if re.match(r"^---(\s|$)", x)]
    bounds = zip([1] + [c + 1 for c in cuts], [c - 1 for c in cuts] + [len(lines)])
    for lo, hi in bounds:
        y = Yaml(text, lo, hi)
        if y.t:
            yield y.parse(), y.tpl


def get(node, *keys):
    for k in keys:
        node = node.get(k) if isinstance(node, dict) else None
    return node


def unknown(v):
    return isinstance(v, str) and ("{{" in v or "${" in v or v.startswith("$"))


def is_true(v):
    return str(v).strip().lower() in ("true", "yes", "on") if v is not None and not isinstance(v, (dict, list)) else False


def is_false(v):
    return str(v).strip().lower() in ("false", "no", "off") if v is not None and not isinstance(v, (dict, list)) else False


def line_of(node, parent=None, key=None, default=1):
    if parent is not None and getattr(parent, "at", None) and key in parent.at:
        return parent.at[key]
    return getattr(node, "line", 0) or default


def templated(node, tpl):
    return any(node.line <= x <= getattr(node, "end", node.line) for x in tpl) if tpl and hasattr(node, "line") else False


# --- minimal HCL reader (subset, see module docstring) ----------------------------------------------------
class Block:
    def __init__(self, type_, labels, line):
        self.type, self.labels, self.line, self.end = type_, labels, line, line
        self.attrs, self.blocks = {}, []

    def a(self, name):
        x = self.attrs.get(name)
        return x[0] if x else None

    def at(self, name):
        x = self.attrs.get(name)
        return x[1] if x else self.line

    def sub(self, t):
        return [b for b in self.blocks if b.type == t]

    @property
    def addr(self):
        return ".".join(self.labels) if self.type == "resource" else ".".join([self.type] + self.labels)


HCL_BLOCK = re.compile(r'^([A-Za-z_][\w-]*)((?:\s+(?:"[^"]*"|[A-Za-z_][\w-]*))*)\s*\{(.*)$')
HCL_ATTR = re.compile(r"^([A-Za-z_][\w-]*)\s*=\s*(.*)$")
HEREDOC = re.compile(r'<<-?\s*"?([A-Za-z_]\w*)"?\s*$')


def hcl_code(line, st):
    """Strip #, // and /* */ comments outside strings. st['c'] carries an open /* across lines."""
    out, i, q = [], 0, False
    while i < len(line):
        if st["c"]:
            j = line.find("*/", i)
            if j < 0:
                return "".join(out).strip()
            st["c"], i = False, j + 2
            continue
        ch = line[i]
        if q:
            out.append(ch)
            if ch == "\\":
                out.append(line[i + 1:i + 2])
                i += 1
            elif ch == '"':
                q = False
        elif ch == '"':
            q = True
            out.append(ch)
        elif ch == "#" or line.startswith("//", i):
            break
        elif line.startswith("/*", i):
            st["c"] = True
            i += 1
        else:
            out.append(ch)
        i += 1
    return "".join(out).strip()


def depth(s):
    d, q, i = 0, False, 0
    while i < len(s):
        ch = s[i]
        if q:
            if ch == "\\":
                i += 1
            elif ch == '"':
                q = False
        elif ch == '"':
            q = True
        elif ch in "([{":
            d += 1
        elif ch in ")]}":
            d -= 1
        i += 1
    return d


def parse_hcl(text):
    lines, root = text.splitlines(), Block("", [], 0)
    stack, st, i = [root], {"c": False}, 0
    while i < len(lines):
        n, code = i + 1, hcl_code(lines[i], st)
        i += 1
        if not code:
            continue
        cur = stack[-1]
        if code.startswith("}"):
            if len(stack) > 1:
                stack.pop().end = n
            continue
        m = HCL_ATTR.match(code)
        if m:
            name, val = m.groups()
            h = HEREDOC.search(val)
            if h:
                body = []
                while i < len(lines) and lines[i].strip() != h.group(1):
                    body.append(lines[i])
                    i += 1
                i += 1
                val = "<<heredoc\n" + "\n".join(body)
            else:
                while depth(val) > 0 and i < len(lines):
                    val += "\n" + hcl_code(lines[i], st)
                    i += 1
            cur.attrs[name] = (val.strip(), n)
            continue
        m = HCL_BLOCK.match(code)
        if m:
            labels = [a or b for a, b in re.findall(r'"([^"]*)"|([A-Za-z_][\w-]*)', m.group(2))]
            b = Block(m.group(1), labels, n)
            cur.blocks.append(b)
            rest = m.group(3).strip()
            if rest.endswith("}"):  # one-line block: `x { a = 1 }`
                am = HCL_ATTR.match(rest[:-1].strip())
                if am:
                    b.attrs[am.group(1)] = (am.group(2).strip(), n)
            else:
                stack.append(b)
    return root


def lit(v):
    """Literal value of an HCL expression, or None if it's not a plain literal (var.x, functions, interpolation)."""
    if v is None:
        return None
    v = v.strip()
    m = re.fullmatch(r'"((?:[^"\\$]|\\.|\$(?!\{))*)"', v)
    if m:
        s = m.group(1)
        return int(s) if re.fullmatch(r"-?\d+", s) else s
    if v in ("true", "false"):
        return v == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return None


def strs(v):
    return re.findall(r'"([^"$]*)"', v or "")


# --- shared helpers ------------------------------------------------------------------------------------------
def image_ref(img):
    """-> (tag, digest) ; tag None when absent."""
    digest = None
    if "@" in img:
        img, digest = img.split("@", 1)
    tail = img.rsplit("/", 1)[-1]
    return (tail.split(":", 1)[1] if ":" in tail else None), digest


def secret_name(name):
    return bool(SECRET_NAME.search(name or "")) and not NOT_SECRET_NAME.search(name or "")


def literal_secret(v):
    return isinstance(v, str) and v.strip() != "" and not unknown(v.strip())


WILD = r"""["']?{k}["']?\s*[:=]\s*\[?\s*["']\*["']\s*\]?"""


def wildcard_statements(text):
    """Count IAM statements (in JSON or jsonencode text) that Allow Action "*" on Resource "*"."""
    hits, stack = 0, []
    for i, ch in enumerate(text):
        if ch == "{":
            stack.append([i, False])
        elif ch == "}" and stack:
            start, child = stack.pop()
            obj = text[start:i + 1]
            has = re.search(r"""["']?(Not)?Action["']?\s*[:=]""", obj)
            if has and not child:
                deny = re.search(r"""["']?Effect["']?\s*[:=]\s*["']Deny""", obj)
                if not deny and re.search(WILD.format(k="Action"), obj) and re.search(WILD.format(k="Resource"), obj):
                    hits += 1
            if (has or child) and stack:
                stack[-1][1] = True
    return hits


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


IGNORE = re.compile(r"iac-check:\s*ignore\s+([\w,-]+)")


# --- the scanner -----------------------------------------------------------------------------------------
class Scan:
    def __init__(self):
        self.findings, self.suppressed, self.skipped, self.files, self.lines = [], [], [], [], {}
        self.kustomized = set()  # image names a kustomization `images:` entry retags

    def add(self, rule, path, line, resource, msg, sev=None, fix=None):
        lines = self.lines.get(path, [])
        for n in (line, line - 1):
            m = IGNORE.search(lines[n - 1]) if 1 <= n <= len(lines) else None
            if m and rule in m.group(1).split(","):
                self.suppressed.append({"rule": rule, "file": path, "line": line})
                return
        target, dsev, title, why, dfix, ref = RULES[rule]
        self.findings.append({"rule": rule, "severity": sev or dsev, "file": path, "line": line, "resource": resource,
                              "title": title, "message": msg, "why": why, "fix": fix or dfix, "reference": ref})

    # Dockerfile -----------------------------------------------------------------------------------------
    def dockerfile(self, path, text):
        instrs, lines, i = [], text.splitlines(), 0
        while i < len(lines):
            n, cur = i + 1, lines[i].strip()
            i += 1
            if not cur or cur.startswith("#"):
                continue
            while cur.endswith("\\") and i < len(lines):
                nxt = lines[i].strip()
                i += 1
                cur = cur[:-1] + (" " + nxt if nxt and not nxt.startswith("#") else "")
            h = re.search(r"<<-?['\"]?(\w+)['\"]?", cur) if cur.split(None, 1)[0].upper() == "RUN" else None
            if h:  # RUN heredoc: body until the marker line
                while i < len(lines) and lines[i].strip() != h.group(1):
                    cur += "\n" + lines[i]
                    i += 1
                i += 1
            parts = cur.split(None, 1)
            instrs.append((n, parts[0].upper(), parts[1] if len(parts) > 1 else ""))
        stages, aliases = [], {}
        for n, ins, arg in instrs:
            if ins == "FROM":
                toks = [t for t in arg.split() if not t.startswith("--")]
                if not toks:
                    continue
                st = {"line": n, "image": toks[0], "alias": None, "user": None}
                if len(toks) >= 3 and toks[1].lower() == "as":
                    st["alias"] = toks[2].lower()
                    aliases[st["alias"]] = st
                stages.append(st)
            elif ins == "USER" and stages:
                stages[-1]["user"] = (arg.split() or [""])[0]
        if not stages:
            return
        seen_alias = set()
        for st in stages:
            img = st["image"]
            if img.lower() in seen_alias or img.lower() == "scratch" or "$" in img:
                pass
            else:
                tag, digest = image_ref(img)
                if digest is None and tag in (None, "latest"):
                    self.add("docker-latest-tag", path, st["line"], img, f"FROM {img} " + ("uses :latest" if tag else "has no tag"))
                elif digest is None:
                    self.add("docker-no-digest", path, st["line"], img, f"FROM {img} is pinned to a tag, not a digest")
            if st["alias"]:
                seen_alias.add(st["alias"])
        final = st = stages[-1]
        for _ in range(20):  # USER carries over from a parent stage used as the base
            parent = aliases.get(st["image"].lower())
            if st["user"] or parent is None or parent is st:
                break
            st = parent
        user, base = st["user"], st["image"].lower()
        nonroot_base = "nonroot" in base or base.startswith("cgr.dev/chainguard/")
        if user is None and not nonroot_base:
            self.add("docker-root-user", path, final["line"], final["image"], "final stage has no USER, so it runs as root")
        elif user and not user.startswith("$") and user.split(":")[0] in ("root", "0"):
            self.add("docker-root-user", path, final["line"], final["image"], f"final stage sets USER {user}")
        for n, ins, arg in instrs:
            if ins == "ADD" and re.search(r"(^|\s)https?://", arg) and "--checksum" not in arg:
                self.add("docker-add-url", path, n, "ADD", "ADD fetches a remote URL with no --checksum")
            if ins == "RUN" and PIPE_SH.search(arg):
                self.add("docker-curl-pipe-sh", path, n, "RUN", "downloads a script and pipes it straight into a shell")
            if ins == "RUN" and re.search(r"\b(apt-get|apt|apk|yum|dnf|microdnf|zypper)\b[^&;|]*\b(install|add)\b[^&;|]*\bsudo\b", arg):
                self.add("docker-sudo", path, n, "RUN", "installs sudo")
            if ins in ("ENV", "ARG"):
                for name, has_val in self.env_names(ins, arg):
                    if secret_name(name) and (ins == "ARG" or has_val):
                        if name.upper().startswith(PUBLIC_PREFIX):  # bundled into client JS anyway: a key that must be browser-safe
                            self.add("docker-secret-env", path, n, f"{ins} {name}", f"{ins} {name} is a public client key baked into "
                                     "the image (value not shown); confirm it is a restricted, browser-safe key", sev="low")
                        else:
                            self.add("docker-secret-env", path, n, f"{ins} {name}",
                                     f"{ins} {name} looks like a secret (value not shown)", sev="high" if ins == "ENV" else "medium")
        if not any(ins == "HEALTHCHECK" for _, ins, _ in instrs) and final["image"].lower() != "scratch":
            self.add("docker-no-healthcheck", path, final["line"], final["image"], "no HEALTHCHECK instruction")

    @staticmethod
    def env_names(ins, arg):
        toks = re.findall(r"""(?:[^\s"']+|"[^"]*"|'[^']*')+""", arg)
        if not toks:
            return []
        if ins == "ENV" and "=" not in toks[0]:  # legacy `ENV NAME value`
            return [(toks[0], len(toks) > 1)]
        out = []
        for t in toks:
            name, eq, val = t.partition("=")
            out.append((name, bool(eq and val.strip("\"'"))))
        return out

    # docker compose ----------------------------------------------------------------------------------------
    def compose(self, path, root):
        services = root.get("services") if isinstance(root, dict) else None
        if not isinstance(services, dict):
            return
        for name, s in services.items():
            if not isinstance(s, M):
                continue
            res = f"service {name}"
            if is_true(s.get("privileged")):
                self.add("compose-privileged", path, s.at["privileged"], res, f"{res} runs privileged")
            if str(s.get("network_mode", "")) == "host":
                self.add("compose-host-network", path, s.at["network_mode"], res, f"{res} uses the host network")
            for v in s.get("volumes") or []:
                src = v.split(":")[0] if isinstance(v, str) else str(v.get("source", "")) if isinstance(v, dict) else ""
                if src.rstrip("/").endswith("docker.sock"):
                    self.add("compose-docker-socket", path, line_of(v, default=s.line), res, f"{res} mounts the Docker socket")
            for p in s.get("ports") or []:
                hit = self.db_port(p)
                if hit:
                    self.add("compose-db-port-exposed", path, line_of(p, default=s.line), res,
                             f"{res} publishes {DB_PORTS[hit]} port {hit} on all interfaces")
            env = s.get("environment")
            pairs = []
            if isinstance(env, M):
                pairs = [(k, v, env.at.get(k, env.line)) for k, v in env.items()]
            elif isinstance(env, list):
                pairs = [(x.partition("=")[0], x.partition("=")[2], x.line) for x in env if isinstance(x, S) and "=" in x]
            for k, v, ln in pairs:
                if secret_name(k) and literal_secret(v):
                    self.add("compose-plaintext-secret", path, ln, res, f"{res}: {k} is set to a literal value (not shown)")

    @staticmethod
    def db_port(p):
        """Return the DB port if this `ports:` entry publishes one on a non-loopback address."""
        if isinstance(p, dict):
            ip, ports = str(p.get("host_ip", "")), [p.get("target"), p.get("published")]
        else:
            s = str(p).split("/")[0]
            if "$" in s:
                return None
            m = re.match(r"^(?:\[([^\]]+)\]|(\d+\.\d+\.\d+\.\d+|localhost)):(.+)$", s)
            ip, rest = ((m.group(1) or m.group(2)), m.group(3)) if m else ("", s)
            ports = rest.split(":")
        if ip.startswith("127.") or ip in ("::1", "localhost"):
            return None
        for x in ports:
            lo, _, hi = str(x or "").partition("-")
            if lo.isdigit():
                for db in DB_PORTS:
                    if int(lo) <= db <= int(hi if hi.isdigit() else lo):
                        return db
        return None

    # Kubernetes ----------------------------------------------------------------------------------------
    def kubernetes(self, path, doc, tpl):
        kind = str(doc.get("kind", ""))
        res = f"{kind}/{get(doc, 'metadata', 'name') or '?'}"
        if kind == "Service":
            return self.k8s_service(path, doc, res)
        spec = doc.get("spec")
        if kind in ("Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job", "ReplicationController"):
            spec = get(spec, "template", "spec")
        elif kind == "CronJob":
            spec = get(spec, "jobTemplate", "spec", "template", "spec")
        elif kind != "Pod":
            return
        if not isinstance(spec, M):
            return
        quiet = templated(spec, tpl) or unknown(spec.get("securityContext"))  # Helm may inject settings; don't guess
        for k in ("hostNetwork", "hostPID", "hostIPC"):
            if is_true(spec.get(k)):
                self.add("k8s-host-namespace", path, spec.at[k], res, f"{res} sets {k}: true")
        for v in spec.get("volumes") or []:
            if isinstance(v, M) and "hostPath" in v:
                self.add("k8s-host-path", path, v.line, res, f"{res} mounts hostPath volume `{v.get('name', '?')}`")
        psc = spec.get("securityContext") if isinstance(spec.get("securityContext"), M) else M()
        sa = spec.get("automountServiceAccountToken")
        if is_true(sa) or (sa is None and not quiet):
            self.add("k8s-sa-token-automount", path, spec.at.get("automountServiceAccountToken", spec.line), res,
                     f"{res} mounts the service account token" + ("" if sa is not None else " (default)"))
        for group in ("initContainers", "containers"):
            for c in spec.get(group) or []:
                if isinstance(c, M):
                    self.k8s_container(path, c, psc, f"{res} container {c.get('name', '?')}", quiet or unknown(c.get("securityContext")))

    def k8s_container(self, path, c, psc, res, quiet):
        ln = c.line
        sc = c.get("securityContext") if isinstance(c.get("securityContext"), M) else M()
        img = c.get("image")
        if isinstance(img, str) and img and not unknown(img) and img.split("@")[0].rsplit(":", 1)[0] not in self.kustomized:
            tag, digest = image_ref(img)
            if digest is None and tag in (None, "latest"):
                self.add("k8s-latest-tag", path, c.at.get("image", ln), res, f"{res} image {img} " + ("uses :latest" if tag else "has no tag"))
        if is_true(sc.get("privileged")):
            self.add("k8s-privileged", path, sc.at["privileged"], res, f"{res} is privileged")
        ape = sc.get("allowPrivilegeEscalation")
        if is_true(ape):
            self.add("k8s-privilege-escalation", path, sc.at["allowPrivilegeEscalation"], res, f"{res} sets allowPrivilegeEscalation: true")
        elif ape is None and not quiet:
            self.add("k8s-privilege-escalation", path, ln, res, f"{res} doesn't set allowPrivilegeEscalation: false")
        rn = sc.get("runAsNonRoot", psc.get("runAsNonRoot"))
        ru = sc.get("runAsUser", psc.get("runAsUser"))
        if ru is not None and str(ru).strip() == "0":
            self.add("k8s-run-as-root", path, ln, res, f"{res} sets runAsUser: 0")
        elif is_false(rn):
            self.add("k8s-run-as-root", path, ln, res, f"{res} sets runAsNonRoot: false")
        elif rn is None and ru is None and not quiet:
            self.add("k8s-run-as-root", path, ln, res, f"{res} has no runAsNonRoot/runAsUser (pod or container)")
        ro = sc.get("readOnlyRootFilesystem")
        if is_false(ro) or (ro is None and not quiet):
            self.add("k8s-writable-rootfs", path, ln, res, f"{res} has a writable root filesystem")
        caps = sc.get("capabilities") if isinstance(sc.get("capabilities"), M) else None
        add = [str(x).upper() for x in (caps.get("add") or [])] if caps else []
        bad = sorted({x.replace("CAP_", "") for x in add} & {"ALL", "SYS_ADMIN", "NET_ADMIN", "SYS_PTRACE", "SYS_MODULE"})
        if bad:
            self.add("k8s-dangerous-capabilities", path, caps.at.get("add", ln), res, f"{res} adds {', '.join(bad)}")
        drop = [str(x).upper() for x in (caps.get("drop") or [])] if caps else []
        if "ALL" not in drop and not (quiet and caps is None) and not any(unknown(x) for x in drop):
            self.add("k8s-capabilities-not-dropped", path, ln, res, f"{res} doesn't drop ALL capabilities")
        mem = get(c, "resources", "limits", "memory")
        if mem is None and not quiet and not unknown(c.get("resources")):
            self.add("k8s-no-memory-limit", path, ln, res, f"{res} has no memory limit")
        for e in c.get("env") or []:
            if isinstance(e, M) and secret_name(str(e.get("name", ""))) and "value" in e and literal_secret(e.get("value")):
                self.add("k8s-env-secret-literal", path, e.at["value"], res, f"{res}: env {e.get('name')} is a literal value (not shown)")

    def k8s_service(self, path, doc, res):
        spec = doc.get("spec") if isinstance(doc.get("spec"), M) else M()
        typ = str(spec.get("type", ""))
        if typ not in ("LoadBalancer", "NodePort") or spec.get("loadBalancerSourceRanges"):
            return
        for p in spec.get("ports") or []:
            if not isinstance(p, M):
                continue
            hit = next((int(str(p[k])) for k in ("port", "targetPort") if str(p.get(k, "")).isdigit() and int(str(p[k])) in DB_PORTS), None)
            if hit:
                self.add("k8s-exposed-db-service", path, p.line, res, f"{res} ({typ}) exposes {DB_PORTS[hit]} port {hit}",
                         sev="high" if typ == "LoadBalancer" else "medium")

    # Terraform -----------------------------------------------------------------------------------------
    def terraform(self, files):
        """files: list of (path, root Block) from one directory, so split resources can be correlated."""
        res = [(p, b) for p, root in files for b in root.blocks if b.type in ("resource", "data") and len(b.labels) >= 2]
        for p, root in files:
            for b in root.sub("provider"):
                for k in ("access_key", "secret_key", "token", "password", "client_secret", "client_certificate_password"):
                    v = lit(b.a(k))
                    if isinstance(v, str) and v:
                        self.add("tf-provider-credentials", p, b.at(k), f"provider.{'.'.join(b.labels)}",
                                 f"provider {'.'.join(b.labels)} has a hardcoded {k} (value not shown)")
        sse = [b for _, b in res if b.labels[0] == "aws_s3_bucket_server_side_encryption_configuration"]
        sse_refs = {m for b in sse for m in re.findall(r"aws_s3_bucket\.([\w-]+)\b", b.a("bucket") or "")}
        sse_unresolved = any(not re.search(r"aws_s3_bucket\.", b.a("bucket") or "") for b in sse)
        for p, b in res:
            t, name = b.labels[0], b.labels[1]
            if b.type == "data":
                if t == "aws_iam_policy_document":
                    for s in b.sub("statement"):
                        if lit(s.a("effect")) != "Deny" and "*" in strs(s.a("actions")) and "*" in strs(s.a("resources")):
                            self.add("iam-wildcard", p, s.line, b.addr, f"{b.addr} has a statement allowing * on *")
                continue
            getattr(self, "tf_" + t, lambda *a: None)(p, b)
            if t in ("aws_iam_policy", "aws_iam_role_policy", "aws_iam_user_policy", "aws_iam_group_policy"):
                if b.a("policy") and wildcard_statements(b.a("policy")):
                    self.add("iam-wildcard", p, b.at("policy"), b.addr, f"{b.addr} allows Action * on Resource *")
            if t == "aws_iam_role":
                for ip in b.sub("inline_policy"):
                    if ip.a("policy") and wildcard_statements(ip.a("policy")):
                        self.add("iam-wildcard", p, ip.line, b.addr, f"{b.addr} inline policy allows Action * on Resource *")
            if t == "aws_s3_bucket" and not b.sub("server_side_encryption_configuration") and name not in sse_refs \
                    and not sse_unresolved and not b.attrs.get("for_each") and not b.attrs.get("count"):
                self.add("s3-no-encryption-config", p, b.line, b.addr, f"{b.addr} has no explicit encryption config (SSE-S3 default applies)")

    def tf_aws_s3_bucket(self, p, b):
        if lit(b.a("acl")) in ("public-read", "public-read-write", "authenticated-read"):
            self.add("s3-public-acl", p, b.at("acl"), b.addr, f"{b.addr} acl = {lit(b.a('acl'))}")

    tf_aws_s3_bucket_acl = tf_aws_s3_bucket

    def tf_aws_s3_bucket_public_access_block(self, p, b):
        off = [k for k in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets")
               if lit(b.a(k)) is False or b.a(k) is None]
        if off:
            self.add("s3-public-access-block", p, b.line, b.addr, f"{b.addr} leaves {', '.join(off)} false (omitted = false)")

    tf_aws_s3_account_public_access_block = tf_aws_s3_bucket_public_access_block

    def sg_check(self, p, b, where, cidrs, proto, frm, to, line):
        open_ = sorted(set(cidrs) & OPEN_CIDRS)
        if not open_:
            return
        pr = lit(proto) if proto is not None else None
        if proto is not None and pr is None:
            return
        if str(pr) in ("-1", "all"):
            ports = sorted(ADMIN_PORTS)
        elif str(pr).lower() in ("icmp", "icmpv6", "1", "58"):
            return
        else:
            f, t = lit(frm), lit(to)
            if not isinstance(f, int) or not isinstance(t, int):
                return
            ports = [x for x in sorted(ADMIN_PORTS) if f <= x <= t]
        if ports:
            names = ", ".join(f"{x} ({ADMIN_PORTS[x]})" for x in ports[:4]) + (" ..." if len(ports) > 4 else "")
            self.add("sg-open-ingress", p, line, b.addr, f"{where} allows {'/'.join(open_)} to {names}")

    def tf_aws_security_group(self, p, b):
        for r in b.sub("ingress"):
            self.sg_check(p, b, b.addr, strs(r.a("cidr_blocks")) + strs(r.a("ipv6_cidr_blocks")),
                          r.a("protocol"), r.a("from_port"), r.a("to_port"), r.line)

    def tf_aws_security_group_rule(self, p, b):
        if lit(b.a("type")) == "ingress":
            self.sg_check(p, b, b.addr, strs(b.a("cidr_blocks")) + strs(b.a("ipv6_cidr_blocks")),
                          b.a("protocol"), b.a("from_port"), b.a("to_port"), b.line)

    def tf_aws_vpc_security_group_ingress_rule(self, p, b):
        self.sg_check(p, b, b.addr, [lit(b.a("cidr_ipv4")), lit(b.a("cidr_ipv6"))],
                      b.a("ip_protocol"), b.a("from_port"), b.a("to_port"), b.line)

    def tf_aws_db_instance(self, p, b):
        if lit(b.a("publicly_accessible")) is True:
            self.add("rds-public", p, b.at("publicly_accessible"), b.addr, f"{b.addr} publicly_accessible = true")
        se = b.a("storage_encrypted")
        inherits = any(b.a(k) for k in ("replicate_source_db", "snapshot_identifier"))
        if lit(se) is False or (se is None and not inherits and (lit(b.a("engine_mode")) or "") != "serverless"):
            self.add("rds-unencrypted", p, b.at("storage_encrypted"), b.addr,
                     f"{b.addr} storage_encrypted " + ("= false" if se else "not set (defaults to false)"))

    tf_aws_rds_cluster = tf_aws_db_instance

    def tf_aws_rds_cluster_instance(self, p, b):
        if lit(b.a("publicly_accessible")) is True:
            self.add("rds-public", p, b.at("publicly_accessible"), b.addr, f"{b.addr} publicly_accessible = true")

    def gcs(self, p, b, members):
        bad = sorted(set(members) & {"allUsers", "allAuthenticatedUsers"})
        if bad:
            self.add("gcs-public", p, b.line, b.addr, f"{b.addr} grants {', '.join(bad)}")

    def tf_google_storage_bucket_iam_member(self, p, b):
        self.gcs(p, b, [lit(b.a("member"))])

    def tf_google_storage_bucket_iam_binding(self, p, b):
        self.gcs(p, b, strs(b.a("members")))

    def tf_google_storage_bucket_access_control(self, p, b):
        self.gcs(p, b, [lit(b.a("entity"))])

    tf_google_storage_default_object_access_control = tf_google_storage_bucket_access_control
    tf_google_storage_object_access_control = tf_google_storage_bucket_access_control

    def tf_azurerm_storage_account(self, p, b):
        for k in ("allow_nested_items_to_be_public", "allow_blob_public_access"):
            if lit(b.a(k)) is True:
                return self.add("azure-blob-public", p, b.at(k), b.addr, f"{b.addr} {k} = true")
        if b.a("allow_nested_items_to_be_public") is None and b.a("allow_blob_public_access") is None:
            self.add("azure-blob-public", p, b.line, b.addr,
                     f"{b.addr} omits allow_nested_items_to_be_public (true on azurerm v3/v4, false on v5+)", sev="medium")

    def tf_azurerm_storage_container(self, p, b):
        if lit(b.a("container_access_type")) in ("blob", "container"):
            self.add("azure-blob-public", p, b.at("container_access_type"), b.addr,
                     f"{b.addr} container_access_type = {lit(b.a('container_access_type'))}")

    def tf_aws_eks_cluster(self, p, b):
        vc = (b.sub("vpc_config") or [None])[0]
        if vc is None:
            return
        pub, cidrs = vc.a("endpoint_public_access"), vc.a("public_access_cidrs")
        if lit(pub) is False or (pub is not None and lit(pub) is None):
            return
        if cidrs is not None and not (cidrs.strip().startswith("[") and set(strs(cidrs)) & OPEN_CIDRS):
            return  # restricted list, or a variable we can't read
        self.add("k8s-api-public-endpoint", p, vc.line, b.addr, f"{b.addr} API endpoint is public and open to 0.0.0.0/0"
                 + ("" if pub else " (endpoint_public_access defaults to true)"))

    def tf_azurerm_kubernetes_cluster(self, p, b):
        priv = b.a("private_cluster_enabled")
        if lit(priv) is True or (priv is not None and lit(priv) is None):
            return
        prof = (b.sub("api_server_access_profile") or [None])[0]
        if (prof and prof.a("authorized_ip_ranges")) or b.a("api_server_authorized_ip_ranges"):
            return
        self.add("k8s-api-public-endpoint", p, b.line, b.addr, f"{b.addr} API server is public with no authorized IP ranges",
                 fix="private_cluster_enabled = true\n# or:\napi_server_access_profile {\n  authorized_ip_ranges = [\"203.0.113.0/24\"]\n}")

    # CloudFormation (best effort) ----------------------------------------------------------------------
    def cloudformation(self, path, doc, text):
        resources = doc.get("Resources")
        if not isinstance(resources, dict):
            return
        cfn_fix = {
            "s3-public-acl": "AccessControl: Private   # better: remove it and set OwnershipControls BucketOwnerEnforced",
            "s3-public-access-block": "PublicAccessBlockConfiguration:\n  BlockPublicAcls: true\n  BlockPublicPolicy: true\n"
                                      "  IgnorePublicAcls: true\n  RestrictPublicBuckets: true",
            "sg-open-ingress": "CidrIp: 10.0.0.0/8   # your VPN/office range",
            "rds-public": "PubliclyAccessible: false",
            "rds-unencrypted": "StorageEncrypted: true",
            "iam-wildcard": "Statement:\n  - Effect: Allow\n    Action: [s3:GetObject]\n    Resource: !Sub '${Bucket.Arn}/*'",
        }

        def ln(lid):
            at = getattr(resources, "at", None)
            if at and lid in at:
                return at[lid]
            m = re.search(r'^\s*"' + re.escape(lid) + r'"\s*:', text, re.M)
            return text.count("\n", 0, m.start()) + 1 if m else 1

        def add(rule, lid, msg):
            self.add(rule, path, ln(lid), lid, msg, fix=cfn_fix[rule])

        for lid, r in resources.items():
            if not isinstance(r, dict):
                continue
            t, props = str(r.get("Type", "")), r.get("Properties") if isinstance(r.get("Properties"), dict) else {}
            if t == "AWS::S3::Bucket":
                if str(props.get("AccessControl", "")) in ("PublicRead", "PublicReadWrite", "AuthenticatedRead"):
                    add("s3-public-acl", lid, f"{lid} AccessControl: {props['AccessControl']}")
                pab = props.get("PublicAccessBlockConfiguration")
                if isinstance(pab, dict):
                    off = [k for k in ("BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls", "RestrictPublicBuckets") if is_false(pab.get(k))]
                    if off:
                        add("s3-public-access-block", lid, f"{lid} sets {', '.join(off)} to false")
            elif t in ("AWS::EC2::SecurityGroup", "AWS::EC2::SecurityGroupIngress"):
                rules = props.get("SecurityGroupIngress") if t == "AWS::EC2::SecurityGroup" else [props]
                for rr in rules if isinstance(rules, list) else []:
                    if not isinstance(rr, dict):
                        continue
                    cidrs = {str(rr.get("CidrIp", "")), str(rr.get("CidrIpv6", ""))} & OPEN_CIDRS
                    proto = str(rr.get("IpProtocol", ""))
                    f, to = str(rr.get("FromPort", "")), str(rr.get("ToPort", ""))
                    if not cidrs:
                        continue
                    if proto == "-1":
                        ports = sorted(ADMIN_PORTS)
                    elif f.lstrip("-").isdigit() and to.lstrip("-").isdigit():
                        ports = [x for x in sorted(ADMIN_PORTS) if int(f) <= x <= int(to)]
                    else:
                        ports = []
                    if ports:
                        add("sg-open-ingress", lid, f"{lid} allows {'/'.join(sorted(cidrs))} to port(s) {', '.join(map(str, ports[:4]))}")
            elif t in ("AWS::RDS::DBInstance", "AWS::RDS::DBCluster"):
                if is_true(props.get("PubliclyAccessible")):
                    add("rds-public", lid, f"{lid} PubliclyAccessible: true")
                se = props.get("StorageEncrypted")
                inherits = any(k in props for k in ("SourceDBInstanceIdentifier", "DBSnapshotIdentifier", "DBClusterIdentifier",
                                                    "SnapshotIdentifier", "SourceDBClusterIdentifier"))
                if is_false(se) or (se is None and not inherits and str(props.get("EngineMode", "")) != "serverless"):
                    add("rds-unencrypted", lid, f"{lid} StorageEncrypted " + ("false" if se is not None else "not set (defaults to false)"))
            elif t.startswith("AWS::IAM::"):
                docs = [props.get("PolicyDocument")] + [x.get("PolicyDocument") for x in props.get("Policies") or [] if isinstance(x, dict)]
                for d in docs:
                    sts = d.get("Statement") if isinstance(d, dict) else None
                    for s in sts if isinstance(sts, list) else [sts] if isinstance(sts, dict) else []:
                        if not isinstance(s, dict) or str(s.get("Effect")) == "Deny":
                            continue
                        act, rsc = s.get("Action"), s.get("Resource")
                        if "*" in (act if isinstance(act, list) else [act]) and "*" in (rsc if isinstance(rsc, list) else [rsc]):
                            add("iam-wildcard", lid, f"{lid} allows Action * on Resource *")

    # dispatch ------------------------------------------------------------------------------------------
    def file(self, path, kind, text):
        self.lines[path] = text.splitlines()
        try:
            if kind == "dockerfile":
                self.files.append(path)
                return self.dockerfile(path, text)
            if kind == "json":
                if "AWS::" not in text:
                    return
                doc = json.loads(text)
                if isinstance(doc, dict) and isinstance(doc.get("Resources"), dict):
                    self.files.append(path)
                    self.cloudformation(path, doc, text)
                return
            if kind == "compose":
                self.files.append(path)
                for doc, _ in yaml_docs(text):
                    self.compose(path, doc)
                return
            if not re.search(r"^\s*(apiVersion|AWSTemplateFormatVersion|Resources)\s*:", text, re.M):
                return
            counted = False
            for doc, tpl in yaml_docs(text):
                if not isinstance(doc, M):
                    continue
                if "apiVersion" in doc and "kind" in doc:
                    self.kubernetes(path, doc, tpl)
                elif "AWSTemplateFormatVersion" in doc or (isinstance(doc.get("Resources"), dict) and "AWS::" in text):
                    self.cloudformation(path, doc, text)
                else:
                    continue
                if not counted:
                    self.files.append(path)
                    counted = True
        except (RecursionError, ValueError, IndexError, AttributeError, TypeError, KeyError) as e:
            self.skipped.append({"file": path, "reason": f"could not parse ({type(e).__name__})"})


def kind_of(path):
    b = os.path.basename(path).lower()
    if b.endswith((".md", ".txt", ".ignore")):
        return None
    if b.startswith(("dockerfile", "containerfile")) or b.endswith(".dockerfile"):
        return "dockerfile"
    if b.endswith(".tf"):
        return "terraform"
    if re.match(r"^(docker-)?compose[\w.-]*\.ya?ml$", b):
        return "compose"
    if b.endswith((".yaml", ".yml")):
        return "yaml"
    if b.endswith(".json"):
        return "json"
    return None


def discover(paths):
    out = []
    for p in paths:
        if os.path.isfile(p):
            out.append(p)
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            out += [os.path.join(root, f) for f in sorted(files)]
    return out


def scan(paths):
    s, tf, found = Scan(), {}, discover(paths)
    for p in found:
        if re.match(r"^kustomization\.ya?ml$", os.path.basename(p)):
            for doc, _ in yaml_docs(read_text(p) or ""):
                s.kustomized |= {str(i.get("name")) for i in (doc.get("images") or []) if isinstance(i, dict)} if isinstance(doc, dict) else set()
    for p in found:
        kind = kind_of(p)
        if not kind:
            continue
        text = read_text(p)
        if text is None:
            s.skipped.append({"file": rel(p), "reason": "unreadable"})
            continue
        rp = rel(p)
        if kind == "terraform":
            s.lines[rp] = text.splitlines()
            s.files.append(rp)
            try:
                tf.setdefault(os.path.dirname(p), []).append((rp, parse_hcl(text)))
            except (RecursionError, ValueError, IndexError) as e:
                s.skipped.append({"file": rp, "reason": f"could not parse ({type(e).__name__})"})
        else:
            s.file(rp, kind, text)
    for files in tf.values():
        s.terraform(files)
    s.findings.sort(key=lambda f: (SEV.index(f["severity"]), f["file"], f["line"]))
    return s


def rel(p):
    r = os.path.relpath(p)
    return (p if r.startswith("..") else r).replace(os.sep, "/")


# --- output ----------------------------------------------------------------------------------------------
def sarif(s):
    level = {"critical": "error", "high": "error", "medium": "warning", "low": "note", "info": "note"}
    score = {"critical": "9.5", "high": "8.0", "medium": "5.5", "low": "3.0", "info": "1.0"}
    ids = list(RULES)
    rules = [{"id": k, "name": k, "shortDescription": {"text": v[2]}, "fullDescription": {"text": v[3]},
              "help": {"text": f"{v[3]}\n\nFix:\n{v[4]}", "markdown": f"{v[3]}\n\n```\n{v[4]}\n```"}, "helpUri": v[5],
              "defaultConfiguration": {"level": level[v[1]]},
              "properties": {"security-severity": score[v[1]], "tags": ["security", "iac", v[0].split(",")[0]]}}
             for k, v in RULES.items()]
    results = [{"ruleId": f["rule"], "ruleIndex": ids.index(f["rule"]), "level": level[f["severity"]],
                "message": {"text": f"{f['message']}. {f['why']}"},
                "locations": [{"physicalLocation": {"artifactLocation": {"uri": f["file"]}, "region": {"startLine": f["line"]}}}],
                "properties": {"severity": f["severity"], "resource": f["resource"]}} for f in s.findings]
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
            "runs": [{"tool": {"driver": {"name": "iac-security-check", "informationUri":
                     "https://github.com/milad-ahmd/agent-skills/tree/main/skills/iac-security-check", "rules": rules}},
                      "results": results}]}


def text_report(s):
    counts = {k: sum(f["severity"] == k for f in s.findings) for k in SEV}
    out = [f"iac-security-check: {len(s.findings)} findings in {len(s.files)} files scanned ("
           + ", ".join(f"{n} {k}" for k, n in counts.items() if n) + ")"
           + (f", {len(s.suppressed)} suppressed" if s.suppressed else "")]
    shown = set()
    for f in s.findings:
        out += ["", f"{f['severity'].upper():8} {f['rule']}  {f['file']}:{f['line']}  [{f['resource']}]", f"  {f['message']}"]
        if f["rule"] in shown and f["fix"] == RULES[f["rule"]][4]:
            out.append("  fix: same as the first finding of this rule above")
            continue
        shown.add(f["rule"])
        out += [f"  why: {f['why']}", "  fix:"] + ["    " + x for x in f["fix"].splitlines()] + [f"  ref: {f['reference']}"]
    for k in s.skipped:
        out.append(f"\nskipped {k['file']}: {k['reason']}")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find security misconfigurations in infrastructure-as-code.")
    ap.add_argument("paths", nargs="*", default=["."])
    fmt = ap.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--sarif", action="store_true")
    ap.add_argument("--fail-on", default="high", choices=SEV)
    ap.add_argument("--list-rules", action="store_true", help="print the rule table and exit")
    a = ap.parse_args(argv)
    if a.list_rules:
        for k, v in RULES.items():
            print(f"{k:30} {v[1]:8} {v[0]:24} {v[2]}")
        return 0
    s = scan(a.paths)
    if not s.files:
        print("iac-security-check: no Dockerfile, compose, Kubernetes, Terraform or CloudFormation files found", file=sys.stderr)
        for k in s.skipped:
            print(f"skipped {k['file']}: {k['reason']}", file=sys.stderr)
        return 2
    if a.sarif:
        print(json.dumps(sarif(s), indent=2))
    elif a.json:
        counts = {k: sum(f["severity"] == k for f in s.findings) for k in SEV}
        print(json.dumps({"files_scanned": len(s.files), "counts": counts, "findings": s.findings,
                          "suppressed": s.suppressed, "skipped": s.skipped}, indent=2))
    else:
        print(text_report(s))
    return 1 if any(SEV.index(f["severity"]) <= SEV.index(a.fail_on) for f in s.findings) else 0


if __name__ == "__main__":
    sys.exit(main())

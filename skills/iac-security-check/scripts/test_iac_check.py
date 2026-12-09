#!/usr/bin/env python3
"""Tests for iac_check.py (stdlib unittest, offline).

Run: python3 -m unittest discover -s skills/iac-security-check/scripts -p 'test_*.py'
Fake secret values are assembled at runtime so no file in this skill holds a secret-looking literal.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from iac_check import RULES, Yaml, parse_hcl, scan, wildcard_statements, yaml_docs  # noqa: E402

SCRIPT = os.path.join(HERE, "iac_check.py")
FAKE = "Zq8" + "vR2" + "mK7" + "pL4"  # fake secret value, built so scanners don't see a literal


def run_files(files):
    """Write {name: text} into a temp dir, scan it, return the Scan."""
    with tempfile.TemporaryDirectory() as t:
        for name, text in files.items():
            p = os.path.join(t, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
        return scan([t])


def rules_of(files):
    return {f["rule"] for f in run_files(files).findings}


def cli(files, *args):
    with tempfile.TemporaryDirectory() as t:
        for name, text in files.items():
            with open(os.path.join(t, name), "w") as f:
                f.write(text)
        r = subprocess.run([sys.executable, SCRIPT, ".", *args], capture_output=True, text=True, cwd=t)
        return r.returncode, r.stdout


GOOD_POD = """apiVersion: v1
kind: Pod
metadata: {name: ok}
spec:
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
  containers:
    - name: app
      image: ghcr.io/acme/app:1.2.3
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: [ALL]
      resources:
        limits: {memory: 256Mi}
"""


def pod(change):
    return GOOD_POD.replace(*change)


TF_SG = """resource "aws_security_group" "web" {
  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = ["%s"]
  }
}
"""

# (rule, filename, vulnerable, fixed)
CASES = [
    ("docker-root-user", "Dockerfile", "FROM python:3.12-slim\nHEALTHCHECK CMD true\n",
     "FROM python:3.12-slim\nHEALTHCHECK CMD true\nUSER 10001\n"),
    ("docker-latest-tag", "Dockerfile", "FROM node:latest\nUSER node\n", "FROM node:22.12-alpine\nUSER node\n"),
    ("docker-no-digest", "Dockerfile", "FROM node:22\nUSER node\n", "FROM node:22@sha256:" + "a" * 64 + "\nUSER node\n"),
    ("docker-add-url", "Dockerfile", "FROM a:1\nADD https://x.example/t.tgz /t\nUSER 1\n",
     "FROM a:1\nADD --checksum=sha256:abc https://x.example/t.tgz /t\nUSER 1\n"),
    ("docker-curl-pipe-sh", "Dockerfile", "FROM a:1\nRUN curl -fsSL https://x.example/i.sh \\\n  | bash\nUSER 1\n",
     "FROM a:1\nRUN curl -fsSLo /tmp/i.sh https://x.example/i.sh && sh /tmp/i.sh\nUSER 1\n"),
    ("docker-secret-env", "Dockerfile", "FROM a:1\nENV API_TOKEN=" + FAKE + "\nUSER 1\n", "FROM a:1\nENV GPG_KEY=ABCDEF\nENV TOKEN_FILE=/run/s\nUSER 1\n"),
    ("docker-sudo", "Dockerfile", "FROM a:1\nRUN apt-get update && apt-get install -y curl sudo\nUSER 1\n",
     "FROM a:1\nRUN apt-get update && apt-get install -y curl\nUSER 1\n"),
    ("docker-no-healthcheck", "Dockerfile", "FROM a:1\nUSER 1\n", "FROM a:1\nUSER 1\nHEALTHCHECK CMD true\n"),
    ("compose-privileged", "docker-compose.yml", "services:\n  a:\n    image: x:1\n    privileged: true\n",
     "services:\n  a:\n    image: x:1\n    privileged: false\n"),
    ("compose-host-network", "compose.yaml", "services:\n  a:\n    network_mode: host\n", "services:\n  a:\n    network_mode: bridge\n"),
    ("compose-docker-socket", "docker-compose.yml", "services:\n  a:\n    volumes:\n      - /var/run/docker.sock:/var/run/docker.sock:ro\n",
     "services:\n  a:\n    volumes:\n      - ./data:/data\n"),
    ("compose-db-port-exposed", "docker-compose.yml", "services:\n  db:\n    ports:\n      - \"5432:5432\"\n",
     "services:\n  db:\n    ports:\n      - \"127.0.0.1:5432:5432\"\n"),
    ("compose-plaintext-secret", "docker-compose.yml", "services:\n  db:\n    environment:\n      POSTGRES_PASSWORD: " + FAKE + "\n",
     "services:\n  db:\n    environment:\n      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}\n"),
    ("k8s-privileged", "p.yaml", pod(("allowPrivilegeEscalation: false", "allowPrivilegeEscalation: false\n        privileged: true")), GOOD_POD),
    ("k8s-privilege-escalation", "p.yaml", pod(("allowPrivilegeEscalation: false", "allowPrivilegeEscalation: true")), GOOD_POD),
    ("k8s-run-as-root", "p.yaml", pod(("runAsNonRoot: true", "runAsUser: 0")), GOOD_POD),
    ("k8s-writable-rootfs", "p.yaml", pod(("readOnlyRootFilesystem: true", "readOnlyRootFilesystem: false")), GOOD_POD),
    ("k8s-host-namespace", "p.yaml", pod(("automountServiceAccountToken: false", "automountServiceAccountToken: false\n  hostPID: true")), GOOD_POD),
    ("k8s-host-path", "p.yaml", GOOD_POD + "  volumes:\n    - name: h\n      hostPath: {path: /}\n",
     GOOD_POD + "  volumes:\n    - name: h\n      emptyDir: {}\n"),
    ("k8s-dangerous-capabilities", "p.yaml", pod(("drop: [ALL]", "drop: [ALL]\n          add: [SYS_ADMIN]")),
     pod(("drop: [ALL]", "drop: [ALL]\n          add: [NET_BIND_SERVICE]"))),
    ("k8s-capabilities-not-dropped", "p.yaml", pod(("drop: [ALL]", "drop: [NET_RAW]")), GOOD_POD),
    ("k8s-no-memory-limit", "p.yaml", pod(("limits: {memory: 256Mi}", "requests: {cpu: 100m}")), GOOD_POD),
    ("k8s-latest-tag", "p.yaml", pod(("app:1.2.3", "app:latest")), GOOD_POD),
    ("k8s-env-secret-literal", "p.yaml", pod(("      resources:", "      env:\n        - name: DB_PASSWORD\n          value: " + FAKE + "\n      resources:")),
     pod(("      resources:", "      env:\n        - name: DB_PASSWORD\n          valueFrom:\n            secretKeyRef: {name: db, key: pw}\n      resources:"))),
    ("k8s-sa-token-automount", "p.yaml", pod(("  automountServiceAccountToken: false\n", "")), GOOD_POD),
    ("k8s-exposed-db-service", "s.yaml", "apiVersion: v1\nkind: Service\nmetadata: {name: db}\nspec:\n  type: LoadBalancer\n  ports:\n    - port: 5432\n",
     "apiVersion: v1\nkind: Service\nmetadata: {name: db}\nspec:\n  type: ClusterIP\n  ports:\n    - port: 5432\n"),
    ("s3-public-acl", "main.tf", 'resource "aws_s3_bucket_acl" "a" {\n  bucket = aws_s3_bucket.b.id\n  acl = "public-read"\n}\n',
     'resource "aws_s3_bucket_acl" "a" {\n  bucket = aws_s3_bucket.b.id\n  acl = "private"\n}\n'),
    ("s3-public-access-block", "main.tf", 'resource "aws_s3_bucket_public_access_block" "a" {\n  bucket = "b"\n  block_public_acls = true\n}\n',
     'resource "aws_s3_bucket_public_access_block" "a" {\n  bucket = "b"\n  block_public_acls = true\n  block_public_policy = true\n'
     '  ignore_public_acls = true\n  restrict_public_buckets = true\n}\n'),
    ("s3-no-encryption-config", "main.tf", 'resource "aws_s3_bucket" "b" {\n  bucket = "b"\n}\n',
     'resource "aws_s3_bucket" "b" {\n  bucket = "b"\n}\nresource "aws_s3_bucket_server_side_encryption_configuration" "e" {\n'
     '  bucket = aws_s3_bucket.b.id\n  rule {\n    apply_server_side_encryption_by_default { sse_algorithm = "aws:kms" }\n  }\n}\n'),
    ("sg-open-ingress", "main.tf", TF_SG % "0.0.0.0/0", TF_SG % "10.0.0.0/8"),
    ("rds-public", "main.tf", 'resource "aws_db_instance" "d" {\n  publicly_accessible = true\n  storage_encrypted = true\n}\n',
     'resource "aws_db_instance" "d" {\n  publicly_accessible = false\n  storage_encrypted = true\n}\n'),
    ("rds-unencrypted", "main.tf", 'resource "aws_db_instance" "d" {\n  engine = "postgres"\n}\n',
     'resource "aws_db_instance" "d" {\n  engine = "postgres"\n  storage_encrypted = true\n}\n'),
    ("iam-wildcard", "main.tf", 'resource "aws_iam_policy" "p" {\n  policy = jsonencode({\n    Statement = [{\n      Effect = "Allow"\n'
     '      Action = "*"\n      Resource = "*"\n    }]\n  })\n}\n',
     'resource "aws_iam_policy" "p" {\n  policy = jsonencode({\n    Statement = [{\n      Effect = "Allow"\n'
     '      Action = ["s3:GetObject"]\n      Resource = "*"\n    }]\n  })\n}\n'),
    ("gcs-public", "main.tf", 'resource "google_storage_bucket_iam_member" "m" {\n  member = "allUsers"\n}\n',
     'resource "google_storage_bucket_iam_member" "m" {\n  member = "group:x@example.com"\n}\n'),
    ("azure-blob-public", "main.tf", 'resource "azurerm_storage_account" "s" {\n  allow_nested_items_to_be_public = true\n}\n',
     'resource "azurerm_storage_account" "s" {\n  allow_nested_items_to_be_public = false\n}\n'),
    ("k8s-api-public-endpoint", "main.tf", 'resource "aws_eks_cluster" "c" {\n  vpc_config {\n    subnet_ids = var.s\n  }\n}\n',
     'resource "aws_eks_cluster" "c" {\n  vpc_config {\n    endpoint_public_access = false\n  }\n}\n'),
    ("tf-provider-credentials", "main.tf", 'provider "aws" {\n  region = "eu-west-1"\n  secret_key = "' + FAKE + '"\n}\n',
     'provider "aws" {\n  region = "eu-west-1"\n  secret_key = var.secret_key\n}\n'),
]


class Rules(unittest.TestCase):
    def test_every_rule_has_a_vulnerable_and_fixed_case(self):
        self.assertEqual({c[0] for c in CASES}, set(RULES))

    def test_good_pod_is_clean(self):
        self.assertEqual(rules_of({"p.yaml": GOOD_POD}), set())

    def test_multistage_user_and_stage_alias(self):
        df = "FROM golang:1.23 AS build\nRUN go build\nFROM gcr.io/distroless/static:nonroot\nCOPY --from=build /a /a\nHEALTHCHECK CMD [\"/a\"]\n"
        self.assertEqual(rules_of({"Dockerfile": df}) & {"docker-root-user", "docker-latest-tag"}, set())
        df2 = "FROM node:22 AS base\nUSER node\nFROM base\nHEALTHCHECK CMD true\n"
        self.assertNotIn("docker-root-user", rules_of({"Dockerfile": df2}))
        self.assertNotIn("docker-latest-tag", rules_of({"Dockerfile": df2}))  # `FROM base` is a stage, not an image

    def test_compose_long_ports_and_list_env(self):
        y = ("services:\n  r:\n    ports:\n      - target: 6379\n        published: 6379\n"
             "    environment:\n      - REDIS_PASSWORD=" + FAKE + "\n      - REDIS_HOST=r\n")
        self.assertEqual(rules_of({"compose.yml": y}), {"compose-db-port-exposed", "compose-plaintext-secret"})

    def test_sg_all_protocols_and_ipv6(self):
        tf = 'resource "aws_vpc_security_group_ingress_rule" "r" {\n  cidr_ipv6 = "::/0"\n  ip_protocol = "-1"\n}\n'
        self.assertIn("sg-open-ingress", rules_of({"a.tf": tf}))
        tf2 = 'resource "aws_security_group_rule" "r" {\n  type = "ingress"\n  from_port = 443\n  to_port = 443\n  protocol = "tcp"\n  cidr_blocks = ["0.0.0.0/0"]\n}\n'
        self.assertNotIn("sg-open-ingress", rules_of({"a.tf": tf2}))

    def test_unknown_values_are_not_findings(self):
        tf = 'resource "aws_db_instance" "d" {\n  publicly_accessible = var.public\n  storage_encrypted = var.enc\n}\n'
        self.assertEqual(rules_of({"a.tf": tf}), set())

    def test_helm_template_silences_missing_rules(self):
        helm = ("apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: {{ include \"c.fullname\" . }}\nspec:\n  template:\n    spec:\n"
                "      securityContext:\n        {{- toYaml .Values.podSecurityContext | nindent 8 }}\n      containers:\n"
                "        - name: app\n          image: \"{{ .Values.image.repository }}:{{ .Values.image.tag }}\"\n"
                "          resources:\n            {{- toYaml .Values.resources | nindent 12 }}\n"
                "{{- if .Values.debug }}\n          securityContext:\n            privileged: true\n{{- end }}\n")
        self.assertEqual(rules_of({"templates/deploy.yaml": helm}), {"k8s-privileged"})

    def test_helm_control_flow_does_not_silence(self):
        helm = GOOD_POD.replace("      image: ghcr.io/acme/app:1.2.3\n", "      image: ghcr.io/acme/app:1.2.3\n{{/* a comment */}}\n{{- if .Values.x }}\n"
                                "      args: [a]\n{{- end }}\n").replace("        readOnlyRootFilesystem: true\n", "")
        self.assertEqual(rules_of({"templates/pod.yaml": helm}), {"k8s-writable-rootfs"})
        inline = GOOD_POD.replace("      securityContext:\n        allowPrivilegeEscalation", "      securityContext: {{ toYaml .Values.sc }}\n"
                                  "      x:\n        allowPrivilegeEscalation")
        self.assertEqual(rules_of({"templates/pod.yaml": inline}), set())

    def test_kustomize_images_and_secret_name_exclusions(self):
        base = pod(("app:1.2.3", "app")).replace("      resources:", "      env:\n        - name: REFRESH_TOKEN_EXPIRATION\n"
                                                   "          value: 7d\n      resources:")
        self.assertEqual(rules_of({"p.yaml": base}), {"k8s-latest-tag"})
        kz = "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nimages:\n  - name: ghcr.io/acme/app\n    newTag: v1\n"
        self.assertEqual(rules_of({"p.yaml": base, "kustomization.yaml": kz}), set())

    def test_public_client_key_is_low(self):
        s = run_files({"Dockerfile": "FROM a:1\nENV NEXT_PUBLIC_MAPS_API_KEY=" + FAKE + "\nUSER 1\nHEALTHCHECK CMD true\n"})
        self.assertEqual([(f["rule"], f["severity"]) for f in s.findings if f["rule"] == "docker-secret-env"], [("docker-secret-env", "low")])

    def test_cloudformation_yaml_and_json(self):
        y = ("AWSTemplateFormatVersion: '2010-09-09'\nResources:\n  Db:\n    Type: AWS::RDS::DBInstance\n    Properties:\n"
             "      PubliclyAccessible: true\n      StorageEncrypted: !Ref Enc\n  Sg:\n    Type: AWS::EC2::SecurityGroup\n    Properties:\n"
             "      SecurityGroupIngress:\n        - IpProtocol: tcp\n          FromPort: 3389\n          ToPort: 3389\n          CidrIp: 0.0.0.0/0\n")
        s = run_files({"stack.yaml": y})
        self.assertEqual({(f["rule"], f["line"]) for f in s.findings}, {("rds-public", 3), ("sg-open-ingress", 8)})
        j = {"Resources": {"Admin": {"Type": "AWS::IAM::ManagedPolicy", "Properties": {"PolicyDocument": {
            "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]}}}}}
        s = run_files({"stack.json": json.dumps(j, indent=2)})
        self.assertEqual([(f["rule"], f["line"]) for f in s.findings], [("iam-wildcard", 3)])


def _twin(rule, name, bad, good):
    def test(self):
        self.assertIn(rule, rules_of({name: bad}))
        self.assertNotIn(rule, rules_of({name: good}))
    return test


for _c in CASES:  # one test per rule: vulnerable file flags it, fixed twin doesn't
    setattr(Rules, "test_twin_" + _c[0].replace("-", "_"), _twin(*_c))


class YamlSubset(unittest.TestCase):
    def test_multi_doc_keeps_absolute_lines(self):
        docs = [d for d, _ in yaml_docs("a: 1\n---\n# c\nb: 2\n---\n---\nc:\n  - x\n")]
        self.assertEqual([list(d) for d in docs], [["a"], ["b"], ["c"]])
        self.assertEqual((docs[1].at["b"], docs[2]["c"][0].line), (4, 8))

    def test_nested_lists_and_maps(self):
        y = Yaml("a:\n  - name: x\n    ports:\n      - 1\n      - 2\n  - - p\n    - q\nb: {k: v, n: [1, 2]}\n").parse()
        self.assertEqual(list(y["a"][0]["ports"]), ["1", "2"])
        self.assertEqual(list(y["a"][1]), ["p", "q"])
        self.assertEqual(y["b"]["k"], "v")

    def test_block_scalars_and_comments(self):
        y = Yaml("run: |\n  one # not a comment\n\n  two\nfold: >-\n  a\n  b\nk: v  # comment\nq: \"a # b\"\n").parse()
        self.assertEqual(y["run"], "one # not a comment\n\ntwo")
        self.assertEqual((y["k"], y["q"]), ("v", "a # b"))
        self.assertIn("a", y["fold"])

    def test_cfn_short_tags(self):
        y = Yaml("A: !Ref X\nB: !Sub |\n  hi ${X}\nC: !If [c, a, b]\n").parse()
        self.assertEqual(y["A"], "!Ref X")
        self.assertEqual(y["B"], "hi ${X}")
        self.assertEqual(list(y["C"]), ["c", "a", "b"])


class HclSubset(unittest.TestCase):
    def test_nested_blocks_lists_and_comments(self):
        root = parse_hcl('# top\nresource "aws_security_group" "web" { // c\n  name = "web" # n\n  tags = {\n    a = "b"\n  }\n'
                         '  ingress {\n    cidr_blocks = [\n      "0.0.0.0/0", # any\n      "10.0.0.0/8",\n    ]\n  }\n'
                         '  /* ingress {\n  } */\n  lifecycle { create_before_destroy = true }\n}\n')
        r = root.blocks[0]
        self.assertEqual((r.type, r.labels, r.a("name")), ("resource", ["aws_security_group", "web"], '"web"'))
        self.assertEqual(len(r.sub("ingress")), 1)
        self.assertIn('"10.0.0.0/8"', r.sub("ingress")[0].a("cidr_blocks"))
        self.assertEqual(r.sub("lifecycle")[0].a("create_before_destroy"), "true")
        self.assertIn("tags", r.attrs)

    def test_heredoc_is_kept_as_text_and_skipped(self):
        root = parse_hcl('resource "aws_iam_policy" "p" {\n  policy = <<EOF\n{"Statement": [{"Effect": "Allow", "Action": "*", '
                         '"Resource": "*"}]}\nEOF\n  name = "x"\n}\n')
        r = root.blocks[0]
        self.assertEqual(r.a("name"), '"x"')
        self.assertEqual(wildcard_statements(r.a("policy")), 1)

    def test_iam_statement_split(self):
        text = '{"Statement": [{"Effect": "Allow", "Action": "*", "Resource": "arn:aws:s3:::b"},' \
               ' {"Effect": "Allow", "Action": "s3:Get*", "Resource": "*"}, {"Effect": "Deny", "Action": "*", "Resource": "*"}]}'
        self.assertEqual(wildcard_statements(text), 0)


class Behaviour(unittest.TestCase):
    def test_suppression_same_line_and_line_above(self):
        df = "FROM node:latest  # iac-check: ignore docker-latest-tag pinned by renovate\nUSER node\nHEALTHCHECK CMD true\n"
        s = run_files({"Dockerfile": df})
        self.assertEqual(([f["rule"] for f in s.findings], len(s.suppressed)), ([], 1))
        tf_inner = TF_SG.replace("  ingress {", "  # iac-check: ignore sg-open-ingress bastion\n  ingress {") % "0.0.0.0/0"
        self.assertNotIn("sg-open-ingress", rules_of({"a.tf": tf_inner}))
        self.assertIn("sg-open-ingress", rules_of({"a.tf": TF_SG.replace("  ingress {", "  # iac-check: ignore rds-public\n  ingress {") % "0.0.0.0/0"}))

    def test_secret_values_never_printed(self):
        files = {"Dockerfile": "FROM a:1\nENV DB_PASSWORD=" + FAKE + "\n",
                 "docker-compose.yml": "services:\n  a:\n    environment:\n      API_KEY: " + FAKE + "\n",
                 "main.tf": 'provider "aws" {\n  access_key = "' + FAKE + '"\n}\n'}
        for fmt in ([], ["--json"], ["--sarif"]):
            code, out = cli(files, *fmt)
            self.assertEqual(code, 1)
            self.assertNotIn(FAKE, out)
            self.assertIn("not shown", out)

    def test_sarif_shape(self):
        code, out = cli({"Dockerfile": "FROM node:latest\n"}, "--sarif")
        d = json.loads(out)
        self.assertEqual(d["version"], "2.1.0")
        run = d["runs"][0]
        ids = [r["id"] for r in run["tool"]["driver"]["rules"]]
        res = run["results"][0]
        self.assertEqual(ids[res["ruleIndex"]], res["ruleId"])
        loc = res["locations"][0]["physicalLocation"]
        self.assertEqual(loc["region"]["startLine"], 1)
        self.assertEqual(loc["artifactLocation"]["uri"], "Dockerfile")  # relative to the scan cwd
        self.assertIn(res["level"], ("error", "warning", "note"))

    def test_exit_codes(self):
        self.assertEqual(cli({"README.md": "hi"})[0], 2)
        self.assertEqual(cli({"Dockerfile": "FROM a:1\nUSER 1\nHEALTHCHECK CMD true\n"})[0], 0)  # only low docker-no-digest
        self.assertEqual(cli({"Dockerfile": "FROM a:1\nUSER 1\nHEALTHCHECK CMD true\n"}, "--fail-on", "low")[0], 1)
        self.assertEqual(cli({"Dockerfile": "FROM a:1\nRUN curl x | sh\nUSER 1\n"})[0], 1)

    def test_parse_error_is_reported_not_clean(self):
        s = run_files({"bad.json": '{"Resources": {"AWS::x": '})
        self.assertEqual([k["file"].endswith("bad.json") for k in s.skipped], [True])


if __name__ == "__main__":
    unittest.main()

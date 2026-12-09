# Sources

Every rule in `scripts/iac_check.py` and the source it follows. The URLs were fetched and checked in December 2026. registry.terraform.io pages are rendered with JavaScript and sometimes returned 503, so their content was checked against the same provider docs on GitHub. Terraform attribute defaults were read from the provider docs on GitHub (`website/docs/r/*.html.markdown` on `main`); the registry.terraform.io pages are the same content.

**Heuristics (this skill's judgement, not a standard):**
- Every severity.
- The secret-name pattern: names containing PASSWORD, SECRET, TOKEN, API_KEY, ACCESS_KEY, PRIVATE_KEY, CLIENT_SECRET or CREDENTIALS, except names ending in _FILE, _PATH, _URL, _EXPIRATION, _TTL, _ID and similar.
- The database port list: 3306, 5432, 6379, 27017, 9200, plus 1433 and 1521 for security groups.
- The capability list SYS_ADMIN, NET_ADMIN, SYS_PTRACE, SYS_MODULE, ALL.
- Treating `NEXT_PUBLIC_`/`VITE_`/`REACT_APP_` keys as low.
- Silencing "missing setting" rules where Helm injects content or a kustomization retags an image.

The CIS Docker Benchmark (https://www.cisecurity.org/benchmark/docker) covers the same ground as the Dockerfile and compose rules. It requires registration, so no section numbers are cited here.

## Dockerfile

| Rule | Source |
|---|---|
| `docker-root-user` | Dockerfile reference, USER: https://docs.docker.com/reference/dockerfile/#user |
| `docker-latest-tag`, `docker-no-digest` | Dockerfile reference, FROM: https://docs.docker.com/reference/dockerfile/#from |
| `docker-add-url` | Dockerfile reference, `ADD --checksum` ("verify the checksum of a remote Git or HTTP resource"): https://docs.docker.com/reference/dockerfile/#add---checksum |
| `docker-curl-pipe-sh` | Heuristic: same reasoning as `docker-add-url`, unverified remote code |
| `docker-secret-env` | Dockerfile reference, ARG ("It isn't recommended to use build arguments for passing secrets") and ENV (values persist and show in `docker inspect`): https://docs.docker.com/reference/dockerfile/ · Build secrets ("Build arguments and environment variables are inappropriate for passing secrets"): https://docs.docker.com/build/building/secrets/ |
| `docker-sudo` | Heuristic. Root-only steps belong before USER (USER reference above). |
| `docker-no-healthcheck` | Dockerfile reference, HEALTHCHECK: https://docs.docker.com/reference/dockerfile/#healthcheck |

## Docker Compose

| Rule | Source |
|---|---|
| `compose-privileged` | Compose services reference, `privileged`: https://docs.docker.com/reference/compose-file/services/ |
| `compose-host-network` | Host network driver: https://docs.docker.com/engine/network/drivers/host/ |
| `compose-docker-socket` | Docker security, daemon attack surface ("only trusted users should be allowed to control your Docker daemon"): https://docs.docker.com/engine/security/ |
| `compose-db-port-exposed` | Port publishing ("Publishing container ports is insecure by default … If you include the localhost IP address (127.0.0.1, or ::1) … only the Docker host can access"): https://docs.docker.com/engine/network/port-publishing/ · Docker bypasses ufw: https://docs.docker.com/engine/network/packet-filtering-firewalls/ |
| `compose-plaintext-secret` | Compose secrets: https://docs.docker.com/compose/how-tos/use-secrets/ |

## Kubernetes

Pod Security Standards: https://kubernetes.io/docs/concepts/security/pod-security-standards/

| Rule | PSS control / source |
|---|---|
| `k8s-privileged` | Baseline, Privileged Containers ("must be disallowed") |
| `k8s-host-namespace` | Baseline, Host Namespaces (hostNetwork/hostPID/hostIPC) |
| `k8s-host-path` | Baseline, HostPath Volumes ("must be forbidden") |
| `k8s-dangerous-capabilities` | Baseline, Capabilities (only AUDIT_WRITE … SYS_CHROOT may be added). The flagged list is a subset (heuristic). |
| `k8s-capabilities-not-dropped` | Restricted, Capabilities ("must drop ALL … only permitted to add back NET_BIND_SERVICE") |
| `k8s-privilege-escalation` | Restricted, Privilege Escalation (allowPrivilegeEscalation must be false) |
| `k8s-run-as-root` | Restricted, Running as Non-root (runAsNonRoot: true) and Non-root user (runAsUser must not be 0). Accepting a non-zero runAsUser instead of runAsNonRoot is a heuristic. |
| `k8s-writable-rootfs` | Not in PSS (heuristic hardening), see the securityContext docs: https://kubernetes.io/docs/tasks/configure-pod-container/security-context/ |
| `k8s-no-memory-limit` | https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/ |
| `k8s-latest-tag` | https://kubernetes.io/docs/concepts/containers/images/ |
| `k8s-env-secret-literal` | Secrets via secretKeyRef: https://kubernetes.io/docs/tasks/inject-data-application/distribute-credentials-secure/ · Secrets: https://kubernetes.io/docs/concepts/configuration/secret/ |
| `k8s-exposed-db-service` | Service types (NodePort "on each Node's IP", LoadBalancer "externally"): https://kubernetes.io/docs/concepts/services-networking/service/ |
| `k8s-sa-token-automount` | automountServiceAccountToken: https://kubernetes.io/docs/tasks/configure-pod-container/configure-service-account/ |

## Terraform and CloudFormation

The Terraform defaults below were read from the provider docs on GitHub. The registry links in the table point to the same pages:
- AWS: https://github.com/hashicorp/terraform-provider-aws/tree/main/website/docs/r (`s3_bucket_acl`, `s3_bucket_public_access_block`, `security_group`, `security_group_rule`, `vpc_security_group_ingress_rule`, `db_instance`, `rds_cluster`, `eks_cluster`). Provider index with the credentials warning: https://github.com/hashicorp/terraform-provider-aws/blob/main/website/docs/index.html.markdown
- azurerm: https://github.com/hashicorp/terraform-provider-azurerm/tree/main/website/docs/r (`storage_account`, `storage_container`, `kubernetes_cluster`). 5.0 upgrade guide: https://github.com/hashicorp/terraform-provider-azurerm/blob/main/website/docs/guides/5.0-upgrade-guide.html.markdown · 3.0 upgrade guide: https://github.com/hashicorp/terraform-provider-azurerm/blob/main/website/docs/guides/3.0-upgrade-guide.html.markdown
- google: https://github.com/hashicorp/terraform-provider-google/blob/main/website/docs/r/storage_bucket_iam.html.markdown

| Rule | Source and verified default |
|---|---|
| `s3-public-acl` | https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/s3_bucket_acl · New buckets have ACLs disabled by default: https://docs.aws.amazon.com/AmazonS3/latest/userguide/about-object-ownership.html |
| `s3-public-access-block` | All four flags "Defaults to `false`" when omitted: https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/s3_bucket_public_access_block · https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-control-block-public-access.html |
| `s3-no-encryption-config` (info) | "Starting January 5, 2023, all new object uploads to Amazon S3 are automatically encrypted": https://docs.aws.amazon.com/AmazonS3/latest/userguide/default-encryption-faq.html |
| `sg-open-ingress` | `-1` means all protocols and ports: https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/security_group · .../vpc_security_group_ingress_rule · .../security_group_rule |
| `rds-public` | `publicly_accessible` default false: https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/db_instance · https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_VPC.WorkingWithRDSInstanceinaVPC.html |
| `rds-unencrypted` | `storage_encrypted` "default is `false`" (db_instance), and false for provisioned / true for serverless (rds_cluster): https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/rds_cluster · "You can only encrypt an Amazon RDS DB instance when you create it": https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Overview.Encryption.html |
| `iam-wildcard` | Least privilege: https://docs.aws.amazon.com/IAM/latest/UserGuide/best-practices.html. That page doesn't name `"*"`/`"*"`; reading it as full admin is the standard interpretation. |
| `gcs-public` | allUsers makes data public: https://cloud.google.com/storage/docs/access-control/making-data-public · https://cloud.google.com/storage/docs/public-access-prevention · https://registry.terraform.io/providers/hashicorp/google/latest/docs/resources/storage_bucket_iam |
| `azure-blob-public` | `allow_nested_items_to_be_public` defaults to `true` in azurerm v3.0.2–v4.x and `false` from v5.0 (5.0 upgrade guide). It replaced `allow_blob_public_access` in 3.x. `container_access_type` defaults to `private`. https://registry.terraform.io/providers/hashicorp/azurerm/latest/docs/resources/storage_account · https://learn.microsoft.com/en-us/azure/storage/blobs/anonymous-read-access-prevent |
| `k8s-api-public-endpoint` | EKS `endpoint_public_access` "Default is `true`", `public_access_cidrs` defaults to `0.0.0.0/0`: https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/eks_cluster · AKS `private_cluster_enabled` defaults to false: https://registry.terraform.io/providers/hashicorp/azurerm/latest/docs/resources/kubernetes_cluster · https://learn.microsoft.com/en-us/azure/aks/api-server-authorized-ip-ranges |
| `tf-provider-credentials` | "Hard-coded credentials are not recommended in any Terraform configuration": https://registry.terraform.io/providers/hashicorp/aws/latest/docs |

CloudFormation checks use the same sources for the matching `AWS::S3::Bucket`, `AWS::EC2::SecurityGroup(Ingress)`, `AWS::RDS::DBInstance/DBCluster` and `AWS::IAM::*` properties.

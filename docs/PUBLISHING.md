# Publishing Guide

This document describes how to publish the PG Guard Agent to container registries.

## Automated Publishing (GitHub Actions)

The repository is configured with GitHub Actions workflows that automatically:

1. **On every push to `main`**: Build and push `latest` tag
2. **On version tags (`v*`)**: Build and push versioned tags
3. **On pull requests**: Build only (no push) for validation

### Setup Requirements

#### 1. GitHub Container Registry (GHCR)

GHCR works automatically with the `GITHUB_TOKEN`. No additional setup required.

Images are published to:
```
ghcr.io/<owner>/<repo>:tag
```

#### 2. Docker Hub

To publish to Docker Hub, configure these repository secrets:

1. Go to **Settings** → **Secrets and variables** → **Actions**
2. Add the following secrets:

| Secret | Description |
|--------|-------------|
| `DOCKERHUB_USERNAME` | Your Docker Hub username |
| `DOCKERHUB_TOKEN` | Docker Hub access token (not password) |

**Creating a Docker Hub Access Token:**
1. Log in to [hub.docker.com](https://hub.docker.com)
2. Go to **Account Settings** → **Security** → **Access Tokens**
3. Click **New Access Token**
4. Name: `github-actions-pg-guard-agent`
5. Permissions: **Read & Write**
6. Copy the token and save as `DOCKERHUB_TOKEN` secret

#### 3. Update Repository Names

Edit `.github/workflows/docker-publish.yml`:

```yaml
env:
  DOCKERHUB_REPO: your-org/pg-guard-agent  # Update this
  GHCR_REPO: ghcr.io/${{ github.repository }}
```

### Publishing a New Version

#### 1. Update Version Numbers

```bash
# Update version in pyproject.toml
sed -i 's/version = ".*"/version = "1.0.0"/' pyproject.toml

# Update Helm chart versions
sed -i 's/version: .*/version: 1.0.0/' charts/pg-guard-agent/Chart.yaml
sed -i 's/appVersion: .*/appVersion: "1.0.0"/' charts/pg-guard-agent/Chart.yaml
```

#### 2. Commit and Tag

```bash
git add -A
git commit -m "Release v1.0.0"
git tag v1.0.0
git push origin main --tags
```

#### 3. Verify Publication

Check the Actions tab for build status, then verify:

```bash
# GHCR
docker pull ghcr.io/pgguard/pg-guard-agent:1.0.0

# Docker Hub
docker pull pgguard/pg-guard-agent:1.0.0
```

### Tag Strategy

The workflow creates these tags automatically:

| Trigger | Tags Created |
|---------|--------------|
| Push to `main` | `latest`, `sha-abc1234` |
| Tag `v1.2.3` | `1.2.3`, `1.2`, `1`, `latest` |
| Tag `v0.1.0` | `0.1.0`, `0.1` (no `0` tag for v0.x) |
| PR #42 | `pr-42` (not pushed to registry) |

### Multi-Architecture Support

Images are built for:
- `linux/amd64` (x86_64)
- `linux/arm64` (Apple Silicon, ARM servers)

---

## Manual Publishing

### Build and Push Manually

```bash
# Login to registries
docker login
docker login ghcr.io

# Build multi-arch image
docker buildx create --use
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  --tag ghcr.io/pgguard/pg-guard-agent:latest \
  --tag pgguard/pg-guard-agent:latest \
  --push .
```

---

## Helm Chart Publishing

### Option 1: GitHub Pages

Host the Helm chart on GitHub Pages:

```bash
# Package the chart
helm package charts/pg-guard-agent

# Create/update index
helm repo index . --url https://charts.pglens.dev

# Push to gh-pages branch
```

### Option 2: OCI Registry (Recommended)

Push Helm charts to the same container registry:

```bash
# Login
helm registry login ghcr.io

# Package and push
helm package charts/pg-guard-agent
helm push pg-guard-agent-0.1.0.tgz oci://ghcr.io/pgguard/charts
```

Users can then install with:

```bash
helm install pg-guard-agent oci://ghcr.io/pgguard/charts/pg-guard-agent --version 0.1.0
```

---

## Verification Checklist

After publishing, verify:

- [ ] Image pulls successfully from GHCR
- [ ] Image pulls successfully from Docker Hub
- [ ] Image runs correctly: `docker run --rm ghcr.io/pgguard/pg-guard-agent:latest --version`
- [ ] Multi-arch works: Test on both AMD64 and ARM64
- [ ] Tags are correct on both registries
- [ ] README is synced to Docker Hub description

---

## Security Notes

1. **Never commit secrets** - Use GitHub Secrets for all credentials
2. **Enable image signing** - The workflow includes SBOM and provenance attestation
3. **Review dependabot PRs** - Keep base images and actions updated
4. **Scan images** - Consider adding Trivy or similar scanning

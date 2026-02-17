# Checklist: Making pg-guard-agent Publicly Available (Organization Repository)

Use this checklist before publishing the agent in a public repository under your organization.

---

## 1. Legal & licensing

- [x] **Add LICENSE file**  
  README references `[LICENSE](LICENSE)` but the file is missing. Add an MIT license file in the project root (e.g. copy from https://choosealicense.com/licenses/mit/). Replace copyright holder with your organization name and year.

- [x] **Update `pyproject.toml` metadata**  
  - Replace placeholder `authors = [{ name = "Your Name", email = "you@example.com" }]` with organization or maintainer details.  
  - Confirm `license = "MIT"` and `readme = "README.md"` are correct.

- [x] **Third-party compliance**  
  Dependencies use compatible licenses (asyncpg, httpx, pydantic, etc.). No additional attribution files are required for standard use; document any org-specific compliance needs.

---

## 2. Repository & organization setup

- [x] **Create the repository** under the organization (e.g. `your-org/pg-guard-agent`).

- [x] **Set repository visibility** to Public (or Internal if only for your org).

- [x] **Set default branch** (e.g. `main`). CI and Docker workflow already reference `main` and `master`.

- [x] **Update documentation URLs**  
  Replace `pgguard` / `github.com/pgguard/pg-guard-agent` with your org and repo where appropriate:
  - **README.md**: Support section (Documentation, Dashboard, Issues).
  - **docs/INSTALLATION.md**: clone URL, image references, support links.
  - **docs/PUBLISHING.md**: image names, Helm registry, checklist links.
  - **charts/pg-guard-agent/Chart.yaml**: `home`, `sources`, maintainers.
  - **charts/pg-guard-agent/values.yaml**: `repository`, `apiUrl` (if you host your own API).
  - **Dockerfile**: `org.opencontainers.image.source` label.

- [x] **Decide on external services**  
  README/docs point to `api.pglens.dev`, `app.pglens.dev`, `docs.pglens.dev`. Either keep these (agent as client of PG Guard cloud) or update to your org’s endpoints and document the change.

---

## 3. CI/CD & secrets

- [ ] **Configure GitHub Actions secrets** (organization or repo level):
  - **Docker Hub** (if you publish there): `DOCKERHUB_USERNAME`, `DOCKERHUB_TOKEN`.
  - **Codecov** (optional): `CODECOV_TOKEN` if you use Codecov and want coverage for the org repo. CI uses `codecov-action` with `fail_ci_if_error: false`, so it can run without a token.

- [ ] **Adjust Docker workflow for your org**  
  In `.github/workflows/docker-publish.yml`, `GHCR_REPO` already uses `${{ github.repository }}` (so it will be `your-org/pg-guard-agent`). Update `DOCKERHUB_REPO` if your Docker Hub namespace differs (e.g. `your-org/pg-guard-agent`).

- [ ] **Verify CI on first push**  
  Push to `main`/`master` and confirm: lint (ruff), format, mypy, tests with PostgreSQL service, coverage upload (if configured), and Docker build (no push on PR).

---

## 4. Documentation & community

- [ ] **Add CONTRIBUTING.md**  
  Describe how to report issues, open PRs, run tests, and (if applicable) code style. Point to this repo’s issue/PR templates.

- [ ] **(Optional) Add CODE_OF_CONDUCT.md**  
  Use [Contributor Covenant](https://www.contributor-covenant.org/) or your org’s template and link it from README or CONTRIBUTING.

- [ ] **GitHub repo settings**  
  - Description and topics (e.g. `postgresql`, `monitoring`, `agent`, `python`).  
  - Website URL if you have a product or docs site.  
  - Optional: issue templates (bug report, feature request), PR template.

- [ ] **SECURITY.md**  
  Already present. Update contact (e.g. `security@your-org.com`) and any org-specific links (dashboard, docs, privacy) if you host your own services.

---

## 5. Security & hygiene

- [ ] **Confirm no secrets in repo**  
  No API keys, passwords, or tokens in code or history. Config uses env vars and `SecretStr`; `.env` is in `.gitignore`; `env.example` has placeholders only.

- [ ] **Sensitive data in logs**  
  Code already avoids logging passwords and agent keys. Keep this in mind when adding new config or debug logs.

- [ ] **Dependency review**  
  Run `pip audit` or use Dependabot (see below). Fix or document known vulnerabilities.

- [ ] **(Optional) Dependabot**  
  Enable Dependabot for `pip` (and Dockerfile if you pin base image) in repo or org settings.

---

## 6. Package & distribution

- [ ] **Docker images**  
  - **GHCR**: Will be `ghcr.io/<your-org>/pg-guard-agent` after first successful run on default branch.  
  - **Docker Hub**: Set `DOCKERHUB_REPO` and secrets; workflow pushes on tags and default branch.

- [ ] **Versioning**  
  Use tags for releases (e.g. `v0.2.0`). Docker workflow uses `v*` tags for semver tagging.

- [ ] **(Optional) PyPI**  
  If you want `pip install pg-guard-agent`, add a workflow to build and publish to PyPI (e.g. on tag push) using trusted publishing or token. Not required for “run from source or Docker” usage.

- [ ] **(Optional) Helm**  
  If you publish a chart, update `docs/PUBLISHING.md` and chart metadata (registry URL, e.g. `oci://ghcr.io/your-org/charts`).

---

## 7. Testing & quality

- [ ] **Tests**  
  `pytest` with integration markers; CI runs against PostgreSQL 15. Run locally with a real DB or use `docker-compose.test.yml` and confirm all tests pass.

- [ ] **Linting & types**  
  CI runs `ruff check`, `ruff format --check`, and `mypy src/`. Fix any failures before release.

- [ ] **Optional: coverage gate**  
  If using Codecov, consider a coverage status check and/or minimum threshold in repo settings.

---

## 8. Final checks before going public

- [ ] **README**  
  Clear quick start, configuration table, and links to docs/support (using your org’s URLs if changed).

- [ ] **Clone and run**  
  Clone the repo in a clean environment, follow README (e.g. Docker or `pip install -e ".[dev]"`), and run the agent and tests.

- [ ] **Changelog (optional)**  
  Add a `CHANGELOG.md` or use GitHub Releases with a short summary for each version.

- [ ] **Branch protection**  
  Enable branch protection for `main` (e.g. require PR reviews, status checks) if your org policy requires it.

---

## Summary table

| Area              | Status / action                                      |
|-------------------|------------------------------------------------------|
| LICENSE           | ❌ Add LICENSE file (MIT)                            |
| pyproject.toml    | ⚠️ Replace "Your Name" author                        |
| Repo under org    | ⬜ Create and set visibility                         |
| Doc URLs          | ⬜ Replace pgguard/github links with org/repo        |
| CI secrets        | ⬜ DOCKERHUB_* (and optionally CODECOV_TOKEN)       |
| CONTRIBUTING      | ❌ Add CONTRIBUTING.md                               |
| CODE_OF_CONDUCT   | ⬜ Optional                                          |
| SECURITY.md       | ✅ Exists; update contact/links if needed            |
| Secrets in repo   | ✅ None found; .env gitignored                       |
| Docker/CI         | ✅ Workflows present; GHCR uses github.repository   |

After completing the checklist, the agent will be ready to be publicly available in your organization’s repository.

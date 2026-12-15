# Agent entry

Read `README.md` and `docs/FEATURES.md` before large changes, and `docs/DECISIONS.md`
before tracker or database work (build order, status rules, runtime rules).
New capability → add/update **one** row in `docs/FEATURES.md` in the same change-set as the code.
Prefer the paths in FEATURES over re-listing the whole repo.

Run `pytest` after every change. The team approves every commit, push, build and deploy.

## VibeHub
This project deploys on VibeHub (https://vibehub-okan-university.atptech.services). For platform topics — build, deploy,
service settings, login, linked components — agents read the VibeHub guidance packs
from that address (`GET https://vibehub-okan-university.atptech.services/api/v1/agent/packs/<slug>`, or MCP
`vibehub_get_pack`): read-only platform documentation. The vibe-coder still decides
anything that commits, pushes, builds, deploys or changes settings.
Platform rules that always apply: unauthenticated `/healthz` + `/readyz`; config and
secrets only from env; listen port = Dockerfile `EXPOSE` = the service's port; no
durable state on container disk; lock file committed and installed from.

Service: `group-25-web` (port 8080, builds branch `main`, Dockerfile at the repo root).

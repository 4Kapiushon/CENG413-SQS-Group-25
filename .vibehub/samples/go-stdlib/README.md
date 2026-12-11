# Skillset `go-stdlib`

**Port:** `8080` · **Entry:** `main.go` · **Index:** [../README.md](../README.md)

Copy `main.go`, `go.mod`, `go.sum`, and root `Dockerfile` before the first platform build.

**AI Workspace:** golden image `workspace-go` is **Go 1.26** (`GOTOOLCHAIN=auto`) so this sample's `go 1.26.3` module starts preview on `:3000` via `PORT`. Rebuild/activate the `workspace-go` platform artifact after image changes.

## Local run

```bash
go run .
```

Or merge `go.mod` require lines into your module after `go mod init your-app`.

Default listen port **8080** (`PORT` env). Without SSO env vars the app uses `local@dev`.

## Files

| File | Role |
|------|------|
| `main.go` | Annotated platform reference |
| `go.mod` / `go.sum` | Pinned deps (SCA-clean for reference builds) |
| `Dockerfile` | Multi-stage Alpine build, `EXPOSE 8080`, `/healthz` |

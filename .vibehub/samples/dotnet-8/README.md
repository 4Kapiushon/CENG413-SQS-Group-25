# Skillset `dotnet-8`

**Port:** `8080` · **Entry:** `Program.cs` · **Index:** [../README.md](../README.md)

Copy `Program.cs`, root `App.csproj`, `packages.lock.json`, and `Dockerfile` before the first platform build.

**Lock file:** `App.csproj` sets `RestorePackagesWithLockFile`, so `dotnet restore` writes `packages.lock.json`; the Dockerfile restores with `--locked-mode` (only what the lock file pins). Commit the updated lock file whenever a `PackageReference` changes.

## Dependencies

`Npgsql`, `StackExchange.Redis`

## Local run

```bash
dotnet restore
dotnet run --project App.csproj
```

Default listen port **8080** (`PORT` / `ASPNETCORE_URLS`). Without SSO env vars the app uses `local@dev`.

AI Workspace (`workspace-dotnet`) forces `PORT=3000` and `ASPNETCORE_URLS=http://0.0.0.0:3000`.

## Stack notes

- Npgsql 6+ accepts `postgresql://` URIs from `DATABASE_URL`.
- `StackExchange.Redis` does not accept `redis://` — sample includes `ParseRedisConfiguration`.
- Alpine runtime: use `appuser`/`appgroup` (see `Dockerfile`) — avoid `addgroup app` collision.
- The deploy Dockerfile restores with `--locked-mode` from `packages.lock.json`; workspace restore does not use `--locked-mode`.

## Files

| File | Role |
|------|------|
| `Program.cs` | Annotated minimal API reference |
| `App.csproj` | net8.0 Web SDK + Npgsql / StackExchange.Redis |
| `Dockerfile` | SDK/runtime Alpine, `EXPOSE 8080`, `/healthz` |

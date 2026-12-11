// VibeHub integration sample — ASP.NET Core 10 (dotnet-10 skillset).
//
// This single Program.cs demonstrates five platform integrations:
//
//   1) SSO login via the platform auth proxy   — VK_AUTH_URL, VK_AUTH_PATH, VK_APP_URL
//   2) AI chat via the platform AI gateway      — VK_LLM_API_KEY, VK_LLM_BASE_URL, VK_AVAILABLE_LLM_MODELS
//   3) Postgres + Redis + Dragonfly + object storage — DATABASE_URL, REDIS_URL, DRAGONFLY_URL,
//      MINIO_*, SEAWEEDFS_*, RUSTFS_*
//   4) Mail via the platform mail gateway       — VK_MAIL_API_URL, VK_MAIL_USER, VK_MAIL_TOKEN
//
// NuGet: Npgsql, StackExchange.Redis
//
// GOLDEN RULE: every VK_*, DATABASE_URL, REDIS_URL, DRAGONFLY_URL, MINIO_*, SEAWEEDFS_* and RUSTFS_*
// value is INJECTED BY THE
// PLATFORM at deploy time. Never hardcode or commit them.
//
// DEBUGGING — use ILogger (LogInformation / LogWarning; never log secrets).
//
// Human (browser): Project → your service → Pods tab → select a pod → Logs (live tail).
//
// Agent (AAT): stream the same stdout over SSE with your agent token (deploy:read):
//   1) GET /api/v1/agent/services/{slug}/pods
//      Authorization: Bearer <agent-token>
//   2) GET /api/v1/agent/services/{slug}/pods/{pod}/logs?follow=true&tail=100
//      Same Authorization header; response is text/event-stream.
//      Parse lines prefixed with "data: " until event stream_end (10 min server cap).
// Build step logs use GET /api/v1/agent/builds/{buildId}/logs?step=… (same SSE shape).
// Do not write logs to files on the container disk — they are lost on pod restart.

using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Npgsql;
using StackExchange.Redis;

var builder = WebApplication.CreateBuilder(args);
var app = builder.Build();
var log = app.Logger;

const string SessionCookie = "app_session";
var auth = VibehubAuth.Load();
var ai = AiConfig.Load();

// =============================================================================
// 1) SSO — the platform does LOGIN ONLY. Your app owns AUTHORIZATION.
// =============================================================================
//
// auth_required=true injects VK_AUTH_* — YOUR middleware must protect routes.
// The edge gateway does not do it for you. "Logged in" != "allowed".
//
// Pods are ephemeral / multi-replica: prefer Redis (REDIS_URL) and/or Dragonfly (DRAGONFLY_URL) sessions with TTL
// on every session key; in-memory cookies alone break across rollout/scale-up.
//
// APP_AUTH_MODE (user-set on your service env, not platform-injected):
//   landing (default) — "/" and "/chat" are public; "/app" requires SSO.
//   gate              — no anonymous pages except "/chat"; "/" sends unauthenticated users to login.
// /login  — starts platform SSO (return_to=/app). /logout — clears your session cookie.

static string AuthMode() =>
    string.Equals(Environment.GetEnvironmentVariable("APP_AUTH_MODE"), "gate", StringComparison.OrdinalIgnoreCase)
        ? "gate" : "landing";

static bool IsPublicPath(string path, string method)
{
    if (string.Equals(method, "OPTIONS", StringComparison.OrdinalIgnoreCase)) return true;
    if (path is "/healthz" or "/readyz" or "/login" or "/logout" or "/chat") return true;
    return AuthMode() == "landing" && path == "/";
}

static void ClearSession(HttpResponse response)
{
    response.Cookies.Delete(SessionCookie);
}

static string SsoStatus(VibehubAuth auth) => auth.Enabled ? "enabled" : "not linked";

async Task<string> ComponentStatusBlockAsync()
{
    var pg = await Ping.PostgresAsync();
    var rd = await Ping.RedisAsync();
    var df = await Ping.DragonflyAsync();
    var mn = await Ping.MinioAsync();
    var sw = await Ping.S3SmokeAsync("SEAWEEDFS");
    var rf = await Ping.S3SmokeAsync("RUSTFS");
    log.LogInformation("components: postgres={Pg} redis={Rd} dragonfly={Df} minio={Mn} seaweedfs={Sw} rustfs={Rf}",
        pg, rd, df, mn, sw, rf);
    return $"postgres:  {pg}\nredis:     {rd}\ndragonfly: {df}\nminio:     {mn}\nseaweedfs: {sw}\nrustfs:    {rf}\n";
}

// Health/readiness probes MUST be registered before auth middleware and bypass SSO.
app.MapGet("/healthz", () => "ok");
app.MapGet("/readyz", () => "ok");

app.Use(async (ctx, next) =>
{
    var path = ctx.Request.Path.Value ?? "/";
    if (IsPublicPath(path, ctx.Request.Method)) { await next(); return; }

    if (!auth.Enabled)
    {
        ctx.Items["user"] = new Identity("local", "local@dev");
        await next();
        return;
    }

    var code = ctx.Request.Query["code"].ToString();
    if (!string.IsNullOrWhiteSpace(code))
    {
        try
        {
            using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(10) };
            var body = new FormUrlEncodedContent(new Dictionary<string, string> { ["code"] = code });
            var resp = await client.PostAsync(auth.TokenUrl(), body);
            if (!resp.IsSuccessStatusCode)
            {
                log.LogWarning("sso: token exchange failed status={Status}", (int)resp.StatusCode);
                ctx.Response.StatusCode = (int)HttpStatusCode.Unauthorized;
                await ctx.Response.WriteAsync("login failed");
                return;
            }
            var identity = JsonSerializer.Deserialize<Identity>(
                await resp.Content.ReadAsStringAsync(),
                new JsonSerializerOptions { PropertyNameCaseInsensitive = true }) ?? new Identity("", "");
            if (string.IsNullOrEmpty(identity.UserKey)) // never fall back to email / bare sub
            {
                ctx.Response.StatusCode = (int)HttpStatusCode.Unauthorized;
                await ctx.Response.WriteAsync("login failed");
                return;
            }
            log.LogInformation("sso: session started user_key={UserKey} idp={Idp}", identity.UserKey, identity.IdpLabel);
            ctx.Response.Cookies.Append(SessionCookie, identity.Email ?? "", new CookieOptions { HttpOnly = true });
            ctx.Response.Redirect("/app");
            return;
        }
        catch (Exception ex)
        {
            log.LogWarning(ex, "sso: token exchange failed");
            ctx.Response.StatusCode = (int)HttpStatusCode.Unauthorized;
            await ctx.Response.WriteAsync("login failed");
            return;
        }
    }

    if (!ctx.Request.Cookies.TryGetValue(SessionCookie, out var email) || string.IsNullOrWhiteSpace(email))
    {
        var returnTo = auth.AppUrl + ctx.Request.Path + ctx.Request.QueryString;
        log.LogInformation("sso: redirecting to login path={Path}", path);
        ctx.Response.Redirect(auth.LoginUrl(returnTo));
        return;
    }
    ctx.Items["user"] = new Identity("", email);
    await next();
});

app.MapGet("/login", (HttpContext ctx) =>
{
    if (!auth.Enabled) return Results.Redirect("/app");
    return Results.Redirect(auth.LoginUrl(auth.AppUrl + "/app"));
});

app.MapGet("/logout", (HttpContext ctx) =>
{
    if (ctx.Request.Cookies.TryGetValue(SessionCookie, out var email) && !string.IsNullOrWhiteSpace(email))
        log.LogInformation("sso: logout email={Email}", email);
    ClearSession(ctx.Response);
    return Results.Redirect("/");
});

app.MapGet("/", async (HttpContext ctx) =>
{
    if (AuthMode() == "gate")
    {
        var user = (Identity)ctx.Items["user"]!;
        return Results.Json(await DashboardAsync(user));
    }
    if (ctx.Request.Cookies.ContainsKey(SessionCookie))
        return Results.Redirect("/app");
    return Results.Text(
        "Welcome — public landing page (no login required).\n"
        + $"sso:      {SsoStatus(auth)}\n"
        + await ComponentStatusBlockAsync()
        + $"mail:     {Mail.Status()}\n"
        + "AI chat: /chat\n"
        + "Send a test mail: POST /mail/test {\"to\": \"you@example.com\"}\n"
        + "Sign in: /login\n"
        + "Set APP_AUTH_MODE=gate to require login before any page.\n");
});

app.MapGet("/chat", () => Results.Content(ChatPages.Html(ai), "text/html"));

app.MapGet("/app", async (HttpContext ctx) =>
{
    var user = (Identity)ctx.Items["user"]!;
    log.LogInformation("app: user={Email}", user.Email);
    return Results.Json(await DashboardAsync(user));
});

async Task<object> DashboardAsync(Identity user) => new
{
    signed_in_as = user.Email,
    ai_model = ai.Model,
    ai_models = ai.Available,
    sso = SsoStatus(auth),
    postgres = await Ping.PostgresAsync(),
    redis = await Ping.RedisAsync(),
    minio = await Ping.MinioAsync(),
    seaweedfs = await Ping.S3SmokeAsync("SEAWEEDFS"),
    rustfs = await Ping.S3SmokeAsync("RUSTFS"),
    mail = Mail.Status(),
    logout = "/logout",
};

app.MapPost("/mail/test", async (MailTestBody body) =>
{
    var to = (body.To ?? "").Trim();
    if (string.IsNullOrEmpty(to))
        return Results.BadRequest("to is required");
    try
    {
        var data = await Mail.SendAsync(new[] { to }, "VibeHub sample: test mail",
            "This is a test email sent via the platform mail gateway.");
        log.LogInformation("mail: queued");
        return Results.Json(new { data });
    }
    catch (Exception ex)
    {
        log.LogWarning(ex, "mail: send failed");
        return Results.StatusCode((int)HttpStatusCode.BadGateway);
    }
});

app.MapPost("/chat", async (ChatBody body) =>
{
    // Public endpoint — no SSO. VK_LLM_API_KEY routes via VK_LLM_BASE_URL gateway.
    // Optional body.model must be in VK_AVAILABLE_LLM_MODELS when that env is set.
    if (!ai.Enabled)
        return Results.StatusCode((int)HttpStatusCode.ServiceUnavailable);

    var msg = (body.Message ?? "").Trim();
    if (string.IsNullOrEmpty(msg))
        return Results.BadRequest("message is required");

    try
    {
        var model = ai.ResolveModel(body.Model);
        var reply = await ai.CompleteAsync(msg, model);
        log.LogInformation("ai: completion model={Model}", model);
        return Results.Json(new { model, reply, total_tokens = 0 });
    }
    catch (Exception ex)
    {
        log.LogError(ex, "ai completion failed");
        return Results.StatusCode((int)HttpStatusCode.BadGateway);
    }
});

var port = Environment.GetEnvironmentVariable("PORT") ?? "8080";
log.LogInformation("listening on :{Port} (sso_enabled={Sso}, ai_enabled={Ai})", port, auth.Enabled, ai.Enabled);
app.Run("http://0.0.0.0:" + port);

// dotnet run  — default PORT 8080 (dotnet-8 skillset)

// UserKey = "{idp_id}:{sub}" is unique across ALL IdPs the platform serves — use it (opaque) as the
// primary key of your users and role assignments. Sub alone is only unique per IdP; Email is not an identifier.
record Identity(string Sub, string Email)
{
    [JsonPropertyName("user_key")] public string UserKey { get; init; } = "";
    [JsonPropertyName("idp_id")] public string IdpId { get; init; } = "";
    [JsonPropertyName("idp_label")] public string IdpLabel { get; init; } = "";
}
record ChatBody(string? Message, string? Model);
record MailTestBody(string? To);

static class Mail
{
    // =============================================================================
    // 4) Mail — platform mail gateway via injected per-service credential
    // =============================================================================
    //
    //   VK_MAIL_API_URL — cluster-internal endpoint to POST to (never the public
    //                      API — this URL is not reachable from outside the cluster)
    //   VK_MAIL_USER     — for future use; non-secret credential handle (not used for auth itself,
    //                      carried for symmetry with the eventual SMTP wrapper)
    //   VK_MAIL_TOKEN    — bearer secret; send as `Authorization: Bearer <token>`
    //
    // All three are injected together, or none at all — check VK_MAIL_TOKEN before
    // using the others. The platform decides the sender identity and relay; this
    // app only supplies recipients, subject, and body. There is no `from` field —
    // supplying one would be rejected, not silently ignored.
    //
    // Minting happens automatically the first time an operator turns mail ON for
    // this service (Settings → Mail) — there is no button in this app's own UI to
    // request a credential; it is provisioned for you.

    public static string Status() =>
        string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("VK_MAIL_TOKEN")) ? "not linked" : "ok";

    public static async Task<Dictionary<string, object>> SendAsync(string[] to, string subject, string text)
    {
        var apiUrl = Environment.GetEnvironmentVariable("VK_MAIL_API_URL");
        var token = Environment.GetEnvironmentVariable("VK_MAIL_TOKEN");
        if (string.IsNullOrWhiteSpace(apiUrl) || string.IsNullOrWhiteSpace(token))
            throw new InvalidOperationException("mail disabled — VK_MAIL_TOKEN not set");

        using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(10) };
        client.DefaultRequestHeaders.Add("Authorization", "Bearer " + token);
        var payload = JsonSerializer.Serialize(new { to, subject, text });
        var resp = await client.PostAsync(apiUrl, new StringContent(payload, Encoding.UTF8, "application/json"));
        if (!resp.IsSuccessStatusCode)
            throw new InvalidOperationException("mail send failed: status " + (int)resp.StatusCode);
        using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync());
        var data = new Dictionary<string, object>();
        if (doc.RootElement.TryGetProperty("data", out var d) && d.TryGetProperty("queue_id", out var q))
            data["queue_id"] = q.GetString() ?? "";
        return data;
    }
}

static class ChatPages
{
    public static string Html(AiConfig ai)
    {
        var models = ai.Available.Count > 0 ? ai.Available : new List<string> { ai.Model };
        var opts = string.Concat(models.Select(m =>
            $"<option value=\"{m}\"{(m == ai.Model ? " selected" : "")}>{m}</option>"));
        return "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>AI Chat</title>"
            + "<style>body{font-family:system-ui,sans-serif;max-width:640px;margin:2rem auto;padding:0 1rem}"
            + "label{display:block;margin-top:1rem;font-weight:600}"
            + "select,textarea,button{font:inherit;width:100%;box-sizing:border-box}"
            + "textarea{min-height:5rem;margin-top:.25rem}"
            + "#out{white-space:pre-wrap;margin-top:1rem;padding:1rem;border:1px solid #ccc;border-radius:4px;min-height:3rem}"
            + "button{margin-top:.75rem;width:auto;padding:.5rem 1.25rem;cursor:pointer}</style></head><body>"
            + "<h1>AI Chat</h1>"
            + "<p>No login required. Models come from <code>VK_AVAILABLE_LLM_MODELS</code> when the platform injects it.</p>"
            + "<label for=\"model\">Model</label><select id=\"model\">" + opts + "</select>"
            + "<label for=\"msg\">Message</label><textarea id=\"msg\" placeholder=\"Ask something…\"></textarea>"
            + "<button id=\"send\" type=\"button\">Send</button><div id=\"out\"></div><script>"
            + "const modelEl=document.getElementById(\"model\");const msgEl=document.getElementById(\"msg\");"
            + "const outEl=document.getElementById(\"out\");const sendBtn=document.getElementById(\"send\");"
            + "sendBtn.onclick=async()=>{const message=msgEl.value.trim();if(!message)return;outEl.textContent=\"…\";"
            + "sendBtn.disabled=true;try{const r=await fetch(\"/chat\",{method:\"POST\",headers:{\"Content-Type\":\"application/json\"},"
            + "body:JSON.stringify({message,model:modelEl.value})});const data=await r.json().catch(()=>({}));"
            + "if(!r.ok){outEl.textContent=data.error||r.statusText;return;}"
            + "outEl.textContent=(data.model?data.model+\": \":\"\")+(data.reply||\"\");"
            + "}catch(e){outEl.textContent=String(e);}finally{sendBtn.disabled=false;}};"
            + "</script></body></html>";
    }
}

sealed class VibehubAuth(bool Enabled, string AuthUrl, string AuthPath, string AppUrl)
{
    public bool Enabled { get; } = Enabled;
    public string AuthUrl { get; } = AuthUrl;
    public string AuthPath { get; } = AuthPath;
    public string AppUrl { get; } = AppUrl;

    public static VibehubAuth Load()
    {
        var authUrl = (Environment.GetEnvironmentVariable("VK_AUTH_URL") ?? "").TrimEnd('/');
        var authPath = (Environment.GetEnvironmentVariable("VK_AUTH_PATH") ?? "").Trim('/');
        var appUrl = (Environment.GetEnvironmentVariable("VK_APP_URL") ?? "").TrimEnd('/');
        var enabled = authUrl.Length > 0 && authPath.Length > 0 && appUrl.Length > 0;
        return new VibehubAuth(enabled, authUrl, authPath, appUrl);
    }

    public string LoginUrl(string returnTo) =>
        AuthUrl + "/auth/" + AuthPath + "/login?return_to=" + Uri.EscapeDataString(returnTo);

    public string TokenUrl() => AuthUrl + "/auth/" + AuthPath + "/token";
}

static class Ping
{
    // =============================================================================
    // 3) Postgres, Redis, MinIO — injected when components are linked
    // =============================================================================
    //
    // Tables/migrations: EF Core or FluentMigrator in-app — no cluster-external DB access.
    // REDIS_URL / DRAGONFLY_URL: shared sessions + TTL. MINIO_*: S3 API, never ./uploads.

    public static async Task<string> PostgresAsync()
    {
        // Npgsql 6.0+ accepts postgresql:// / postgres:// URIs injected as DATABASE_URL.
        var dsn = Environment.GetEnvironmentVariable("DATABASE_URL");
        if (string.IsNullOrWhiteSpace(dsn)) return "not linked";
        try
        {
            await using var conn = new NpgsqlConnection(dsn);
            await conn.OpenAsync();
            await using (var create = new NpgsqlCommand(@"
                CREATE TABLE IF NOT EXISTS vibehub_smoke (
                    id smallint PRIMARY KEY,
                    note text NOT NULL,
                    touched_at timestamptz NOT NULL
                )", conn))
                await create.ExecuteNonQueryAsync();
            await using (var upsert = new NpgsqlCommand(@"
                INSERT INTO vibehub_smoke (id, note, touched_at) VALUES (1, 'sample', now())
                ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.note, touched_at = now()", conn))
                await upsert.ExecuteNonQueryAsync();
            await using var sel = new NpgsqlCommand("SELECT note FROM vibehub_smoke WHERE id = 1", conn);
            var note = await sel.ExecuteScalarAsync() as string;
            if (note != "sample") return "error: unexpected smoke row";
            return "ok (r/w)";
        }
        catch (Exception ex) { return "error: " + ex.Message; }
    }

    public static async Task<string> RedisAsync()
    {
        var raw = Environment.GetEnvironmentVariable("REDIS_URL");
        if (string.IsNullOrWhiteSpace(raw)) return "not linked";
        try
        {
            var options = ParseRedisConfiguration(raw);
            await using var mux = await ConnectionMultiplexer.ConnectAsync(options);
            var db = mux.GetDatabase(options.DefaultDatabase ?? 0);
            return await SmokeRedisKvAsync(db, "vibehub:smoke:redis");
        }
        catch (Exception ex) { return "error: " + ex.Message; }
    }

    // Dragonfly speaks Redis protocol; env is DRAGONFLY_URL (can link alongside Redis).
    public static async Task<string> DragonflyAsync()
    {
        var raw = Environment.GetEnvironmentVariable("DRAGONFLY_URL");
        if (string.IsNullOrWhiteSpace(raw)) return "not linked";
        try
        {
            var options = ParseRedisConfiguration(raw);
            await using var mux = await ConnectionMultiplexer.ConnectAsync(options);
            var db = mux.GetDatabase(0);
            return await SmokeRedisKvAsync(db, "vibehub:smoke:dragonfly");
        }
        catch (Exception ex) { return "error: " + ex.Message; }
    }

    static async Task<string> SmokeRedisKvAsync(IDatabase db, string key)
    {
        var val = DateTime.UtcNow.ToString("O");
        await db.StringSetAsync(key, val, TimeSpan.FromMinutes(2));
        var got = await db.StringGetAsync(key);
        if (!got.HasValue || got.ToString() != val) return "error: smoke mismatch";
        return "ok (r/w)";
    }

    // StackExchange.Redis does not accept redis:// URI strings — map injected REDIS_URL / DRAGONFLY_URL here.
    static ConfigurationOptions ParseRedisConfiguration(string raw)
    {
        var uri = new Uri(raw);
        var port = uri.Port > 0 ? uri.Port : 6379;
        var options = new ConfigurationOptions
        {
            ConnectTimeout = 3000,
            Ssl = string.Equals(uri.Scheme, "rediss", StringComparison.OrdinalIgnoreCase),
            // The linked Redis/Dragonfly pod's IP can change on its own restart even though
            // this hostname (a stable in-cluster Service DNS name) does not. Default
            // AbortOnConnectFail=true would throw if that pod is mid-restart right when this
            // smoke check runs; false lets the multiplexer keep retrying/re-resolving instead.
            AbortOnConnectFail = false,
            // AbortOnConnectFail=false means a command issued right after a failed/mid-restart
            // connect can sit waiting on the command path instead of failing fast at connect
            // time. Bound that wait explicitly — default SyncTimeout is ~5s, which combined
            // with ConnectTimeout could otherwise leave this request hanging up to ~8s.
            SyncTimeout = 3000,
        };
        options.EndPoints.Add(uri.Host + ":" + port);
        if (!string.IsNullOrEmpty(uri.UserInfo))
        {
            var parts = uri.UserInfo.Split(':', 2);
            if (parts.Length > 0 && parts[0].Length > 0) options.User = Uri.UnescapeDataString(parts[0]);
            if (parts.Length > 1) options.Password = Uri.UnescapeDataString(parts[1]);
        }
        var pathDb = uri.AbsolutePath.Trim('/');
        if (int.TryParse(pathDb, out var pathIndex))
            options.DefaultDatabase = pathIndex;
        if (int.TryParse(Environment.GetEnvironmentVariable("REDIS_DB_NUM"), out var userDb))
            options.DefaultDatabase = userDb;
        return options;
    }

    public static async Task<string> MinioAsync()
    {
        var host = Environment.GetEnvironmentVariable("MINIO_ENDPOINT");
        if (string.IsNullOrWhiteSpace(host)) return "not linked";
        var port = Environment.GetEnvironmentVariable("MINIO_PORT") ?? "9000";
        var scheme = string.Equals(Environment.GetEnvironmentVariable("MINIO_USE_SSL"), "true", StringComparison.OrdinalIgnoreCase)
            ? "https" : "http";
        var url = scheme + "://" + host + ":" + port + "/minio/health/live";
        try
        {
            using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(3) };
            var resp = await client.GetAsync(url);
            if (!resp.IsSuccessStatusCode) return "error: status " + (int)resp.StatusCode;
        }
        catch (Exception ex) { return "error: " + ex.Message; }
        var bucket = Environment.GetEnvironmentVariable("MINIO_BUCKET");
        return string.IsNullOrWhiteSpace(bucket) ? "ok" : "ok (bucket=" + bucket + ")";
    }

    // SEAWEEDFS_* / RUSTFS_* — SeaweedFS / RustFS object storage (S3 API).
    //
    // Same six keys as MinIO under a vendor prefix: <P>_ENDPOINT, <P>_PORT, <P>_USE_SSL,
    // <P>_ACCESS_KEY, <P>_SECRET_KEY, <P>_BUCKET. Prefixes differ on purpose so several stores
    // can be linked to one service. Real apps should use an S3 SDK (AWSSDK.S3 with
    // ForcePathStyle = true, region us-east-1); this smoke signs requests by hand (AWS SigV4)
    // only to keep the sample dependency-free.
    //
    // Smoke: create the bucket if missing (RustFS does not create it; SeaweedFS does), then
    // PUT and GET one small object under vibehub-smoke/. Path-style URLs — in-cluster DNS has
    // no per-bucket virtual hosts.
    public static async Task<string> S3SmokeAsync(string prefix)
    {
        string? Env(string key) => Environment.GetEnvironmentVariable(prefix + "_" + key);
        var endpoint = Env("ENDPOINT");
        if (string.IsNullOrWhiteSpace(endpoint)) return "not linked";
        var port = Env("PORT");
        var host = string.IsNullOrWhiteSpace(port) ? endpoint : endpoint + ":" + port;
        var scheme = string.Equals(Env("USE_SSL"), "true", StringComparison.OrdinalIgnoreCase) ? "https" : "http";
        var accessKey = Env("ACCESS_KEY") ?? "";
        var secretKey = Env("SECRET_KEY") ?? "";
        var bucket = Env("BUCKET") ?? "";
        try
        {
            using var client = new HttpClient { BaseAddress = new Uri(scheme + "://" + host), Timeout = TimeSpan.FromSeconds(5) };
            // CreateBucket is idempotent here: 409 BucketAlreadyOwnedByYou counts as success.
            using var mk = await S3SendAsync(client, host, accessKey, secretKey, HttpMethod.Put, "/" + bucket, Array.Empty<byte>());
            if (!mk.IsSuccessStatusCode && mk.StatusCode != HttpStatusCode.Conflict)
                return "error: create bucket status " + (int)mk.StatusCode;
            var key = "/" + bucket + "/vibehub-smoke/" + prefix.ToLowerInvariant() + ".txt";
            var val = DateTime.UtcNow.ToString("O");
            using var put = await S3SendAsync(client, host, accessKey, secretKey, HttpMethod.Put, key, Encoding.UTF8.GetBytes(val));
            if (!put.IsSuccessStatusCode) return "error: put status " + (int)put.StatusCode;
            using var get = await S3SendAsync(client, host, accessKey, secretKey, HttpMethod.Get, key, Array.Empty<byte>());
            if (!get.IsSuccessStatusCode) return "error: get status " + (int)get.StatusCode;
            return await get.Content.ReadAsStringAsync() == val ? "ok (r/w)" : "error: smoke mismatch";
        }
        catch (Exception ex) { return "error: " + ex.Message; }
    }

    static async Task<HttpResponseMessage> S3SendAsync(HttpClient client, string host, string accessKey, string secretKey,
        HttpMethod method, string path, byte[] body)
    {
        var amzDate = DateTime.UtcNow.ToString("yyyyMMdd'T'HHmmss'Z'");
        var day = amzDate[..8];
        var payloadHash = Convert.ToHexString(SHA256.HashData(body)).ToLowerInvariant();
        const string signedHeaders = "host;x-amz-content-sha256;x-amz-date";
        var canonical = string.Join("\n", method.Method, path, "", "host:" + host, "x-amz-content-sha256:" + payloadHash,
            "x-amz-date:" + amzDate, "", signedHeaders, payloadHash);
        var scope = day + "/us-east-1/s3/aws4_request";
        var toSign = string.Join("\n", "AWS4-HMAC-SHA256", amzDate, scope,
            Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(canonical))).ToLowerInvariant());
        var signingKey = Encoding.UTF8.GetBytes("AWS4" + secretKey);
        foreach (var part in new[] { day, "us-east-1", "s3", "aws4_request" })
            signingKey = HMACSHA256.HashData(signingKey, Encoding.UTF8.GetBytes(part));
        var signature = Convert.ToHexString(HMACSHA256.HashData(signingKey, Encoding.UTF8.GetBytes(toSign))).ToLowerInvariant();

        using var req = new HttpRequestMessage(method, path);
        if (method != HttpMethod.Get) req.Content = new ByteArrayContent(body);
        req.Headers.TryAddWithoutValidation("x-amz-content-sha256", payloadHash);
        req.Headers.TryAddWithoutValidation("x-amz-date", amzDate);
        req.Headers.TryAddWithoutValidation("Authorization",
            "AWS4-HMAC-SHA256 Credential=" + accessKey + "/" + scope + ", SignedHeaders=" + signedHeaders + ", Signature=" + signature);
        return await client.SendAsync(req);
    }
}

sealed class AiConfig
{
    // =============================================================================
    // 2) AI — platform AI gateway via injected virtual key
    // =============================================================================
    //
    // VK_LLM_API_KEY (required), VK_LLM_BASE_URL (gateway), VK_AVAILABLE_LLM_MODELS
    // (optional JSON array — authoritative model list for this key when present).

    public string Model { get; }
    public List<string> Available { get; }
    public bool Enabled { get; }
    private readonly string _apiKey;
    private readonly string? _baseUrl;

    private AiConfig(string model, List<string> available, string apiKey, string? baseUrl)
    {
        Model = model;
        Available = available;
        _apiKey = apiKey;
        _baseUrl = baseUrl;
        Enabled = apiKey.Length > 0;
    }

    public static AiConfig Load()
    {
        var apiKey = Environment.GetEnvironmentVariable("VK_LLM_API_KEY") ?? "";
        var baseUrl = Environment.GetEnvironmentVariable("VK_LLM_BASE_URL");
        var model = Environment.GetEnvironmentVariable("VK_LLM_MODEL") ?? "";
        var available = new List<string>();
        var raw = Environment.GetEnvironmentVariable("VK_AVAILABLE_LLM_MODELS");
        if (!string.IsNullOrWhiteSpace(raw))
        {
            try { available = JsonSerializer.Deserialize<List<string>>(raw) ?? []; }
            catch { /* ignore invalid JSON */ }
        }
        if (available.Count > 0 && (string.IsNullOrEmpty(model) || !available.Contains(model)))
            model = available[0];
        else if (string.IsNullOrEmpty(model))
            model = "gpt-4o-mini";
        return new AiConfig(model, available, apiKey, baseUrl);
    }

    public string ResolveModel(string? requested)
    {
        requested = (requested ?? "").Trim();
        if (!string.IsNullOrEmpty(requested))
        {
            if (Available.Count == 0 || Available.Contains(requested)) return requested;
        }
        return Model;
    }

    public async Task<string> CompleteAsync(string message, string? requestedModel = null)
    {
        var model = ResolveModel(requestedModel);
        var root = (_baseUrl ?? "https://api.openai.com/v1").TrimEnd('/');
        using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(30) };
        client.DefaultRequestHeaders.Add("Authorization", "Bearer " + _apiKey);
        var payload = JsonSerializer.Serialize(new
        {
            model,
            max_completion_tokens = 256,
            messages = new object[]
            {
                new { role = "system", content = "You are a concise assistant." },
                new { role = "user", content = message },
            },
        });
        var resp = await client.PostAsync(root + "/chat/completions",
            new StringContent(payload, Encoding.UTF8, "application/json"));
        resp.EnsureSuccessStatusCode();
        using var doc = JsonDocument.Parse(await resp.Content.ReadAsStringAsync());
        return doc.RootElement.GetProperty("choices")[0].GetProperty("message").GetProperty("content").GetString() ?? "";
    }
}

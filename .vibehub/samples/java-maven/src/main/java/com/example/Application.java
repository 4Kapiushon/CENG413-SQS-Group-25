// VibeHub integration sample — Spring Boot (java-maven skillset).
//
// This Application.java demonstrates five platform integrations:
//
//   1) SSO login via the platform auth proxy   — VK_AUTH_URL, VK_AUTH_PATH, VK_APP_URL
//   2) AI chat via the platform AI gateway      — VK_LLM_API_KEY, VK_LLM_BASE_URL, VK_AVAILABLE_LLM_MODELS
//   3) Postgres + Redis + Dragonfly + object storage — DATABASE_URL, REDIS_URL, DRAGONFLY_URL,
//      MINIO_*, SEAWEEDFS_*, RUSTFS_*
//   4) Mail via the platform mail gateway       — VK_MAIL_API_URL, VK_MAIL_USER, VK_MAIL_TOKEN
//
// pom.xml starters: spring-boot-starter-web, postgresql, jedis, com.openai:openai-java
//
// GOLDEN RULE: every VK_*, DATABASE_URL, REDIS_URL, DRAGONFLY_URL, MINIO_*, SEAWEEDFS_* and RUSTFS_*
// value is INJECTED BY THE
// PLATFORM at deploy time. Never hardcode or commit them.
//
// DEBUGGING — use SLF4J (log.info / log.warn; never log secrets).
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

package com.example;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.openai.client.OpenAIClient;
import com.openai.client.okhttp.OpenAIOkHttpClient;
import com.openai.models.chat.completions.ChatCompletion;
import com.openai.models.chat.completions.ChatCompletionCreateParams;
import jakarta.servlet.http.Cookie;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;
import org.springframework.http.*;
import org.springframework.util.LinkedMultiValueMap;
import org.springframework.util.MultiValueMap;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.client.RestClient;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.web.servlet.HandlerInterceptor;
import org.springframework.web.servlet.config.annotation.InterceptorRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;
import redis.clients.jedis.Jedis;

import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.DriverManager;
import java.time.Duration;
import java.time.Instant;
import java.util.*;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

@SpringBootApplication
public class Application {

    private static final Logger log = LoggerFactory.getLogger(Application.class);
    private static final String SESSION_COOKIE = "app_session";

    public static void main(String[] args) {
        SpringApplication.run(Application.class, args);
    }

    // =========================================================================
    // 1) SSO — the platform does LOGIN ONLY. Your app owns AUTHORIZATION.
    // =========================================================================

    record VibehubAuth(boolean enabled, String authUrl, String authPath, String appUrl) {
        static VibehubAuth load() {
            String authUrl = Optional.ofNullable(System.getenv("VK_AUTH_URL")).orElse("").replaceAll("/+$", "");
            String authPath = Optional.ofNullable(System.getenv("VK_AUTH_PATH")).orElse("").replaceAll("^/+|/+$", "");
            String appUrl = Optional.ofNullable(System.getenv("VK_APP_URL")).orElse("").replaceAll("/+$", "");
            boolean enabled = !authUrl.isBlank() && !authPath.isBlank() && !appUrl.isBlank();
            return new VibehubAuth(enabled, authUrl, authPath, appUrl);
        }

        String loginUrl(String returnTo) {
            return authUrl + "/auth/" + authPath + "/login?return_to="
                    + URLEncoder.encode(returnTo, StandardCharsets.UTF_8);
        }

        String tokenUrl() {
            return authUrl + "/auth/" + authPath + "/token";
        }
    }

    // userKey is the platform's "{idp_id}:{sub}" (opaque, unique across ALL IdPs): key users and role
    // assignments on it in production. sub alone is only unique per IdP; email is not an identifier.
    record User(String userKey, String sub, String email) {}

    // --- App session + AUTHORIZATION (your responsibility) -------------------
    //
    // Pods are ephemeral and often run in multiple replicas. In-memory sessions kept
    // inside the app process are lost on restart/rollout and behave inconsistently
    // after scale-up (each replica has its own memory). When REDIS_URL is linked,
    // prefer server-side sessions there — all replicas share the same store, so login
    // state stays consistent. Store only a random session id in the cookie; keep
    // user_key/roles in Redis with a TTL (EXPIRE / SET ... EX) — never omit TTL on session keys.
    // Otherwise use a signed JWT or Postgres-backed sessions — Redis is optional, not required.

    static void setSession(HttpServletResponse response, User user) {
        Cookie cookie = new Cookie(SESSION_COOKIE, user.email());
        cookie.setHttpOnly(true);
        cookie.setPath("/");
        response.addCookie(cookie);
    }

    static void clearSession(HttpServletResponse response) {
        Cookie cookie = new Cookie(SESSION_COOKIE, "");
        cookie.setHttpOnly(true);
        cookie.setPath("/");
        cookie.setMaxAge(0);
        response.addCookie(cookie);
    }

    static String authMode() {
        return "gate".equalsIgnoreCase(System.getenv("APP_AUTH_MODE")) ? "gate" : "landing";
    }

    static boolean isPublicPath(String path, String method) {
        if ("OPTIONS".equalsIgnoreCase(method)) return true;
        if (path.equals("/healthz") || path.equals("/readyz")) return true;
        if (path.equals("/login") || path.equals("/logout")) return true;
        if (path.equals("/chat")) return true;
        return "landing".equals(authMode()) && path.equals("/");
    }

    // --- Public vs gated UX (your product choice) --------------------------------
    //
    // APP_AUTH_MODE (user-set on your service env, not platform-injected):
    //   landing (default) — "/" and "/chat" are public; "/app" requires SSO.
    //   gate              — no anonymous pages except "/chat"; "/" sends unauthenticated users to login.
    //
    // /login  — starts platform SSO (return_to=/app). /logout — clears your session cookie.

    static Optional<User> currentUser(HttpServletRequest request) {
        if (request.getCookies() == null) return Optional.empty();
        for (Cookie c : request.getCookies()) {
            if (SESSION_COOKIE.equals(c.getName()) && c.getValue() != null && !c.getValue().isBlank()) {
                return Optional.of(new User("", "", c.getValue()));
            }
        }
        return Optional.empty();
    }

    static boolean appHasRole(User user, String role) {
        return true; // replace with your DB lookup
    }

    record AiConfig(String model, List<String> available, OpenAIClient client) {}

    @Bean
    VibehubAuth vibehubAuth() {
        return VibehubAuth.load();
    }

    @Bean
    ObjectMapper objectMapper() {
        return new ObjectMapper();
    }

    @Bean
    AiConfig aiConfig(ObjectMapper mapper) {
        String apiKey = Optional.ofNullable(System.getenv("VK_LLM_API_KEY")).orElse("");
        String baseUrl = System.getenv("VK_LLM_BASE_URL");
        String model = Optional.ofNullable(System.getenv("VK_LLM_MODEL")).orElse("");
        List<String> available = new ArrayList<>();
        String raw = System.getenv("VK_AVAILABLE_LLM_MODELS");
        if (raw != null && !raw.isBlank()) {
            try {
                available = mapper.readValue(raw, mapper.getTypeFactory().constructCollectionType(List.class, String.class));
            } catch (Exception ex) {
                log.warn("VK_AVAILABLE_LLM_MODELS is not valid JSON — ignoring");
            }
        }
        if (!available.isEmpty()) {
            if (model.isBlank() || !available.contains(model)) model = available.get(0);
        } else if (model.isBlank()) {
            model = "gpt-4o-mini";
        }
        OpenAIClient client = null;
        if (!apiKey.isBlank()) {
            var builder = OpenAIOkHttpClient.builder().apiKey(apiKey);
            if (baseUrl != null && !baseUrl.isBlank()) builder.baseUrl(baseUrl);
            client = builder.build();
        }
        return new AiConfig(model, available, client);
    }

    static String resolveModel(String requested, AiConfig ai) {
        requested = Optional.ofNullable(requested).orElse("").trim();
        if (!requested.isBlank()) {
            if (ai.available().isEmpty() || ai.available().contains(requested)) return requested;
        }
        return ai.model();
    }

    static List<String> chatModels(AiConfig ai) {
        return ai.available().isEmpty() ? List.of(ai.model()) : ai.available();
    }

    static String chatPageHtml(AiConfig ai) {
        StringBuilder opts = new StringBuilder();
        for (String m : chatModels(ai)) {
            opts.append("<option value=\"").append(m).append("\"");
            if (m.equals(ai.model())) opts.append(" selected");
            opts.append(">").append(m).append("</option>");
        }
        return """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>AI Chat</title>
<style>
body{font-family:system-ui,sans-serif;max-width:640px;margin:2rem auto;padding:0 1rem}
label{display:block;margin-top:1rem;font-weight:600}
select,textarea,button{font:inherit;width:100%;box-sizing:border-box}
textarea{min-height:5rem;margin-top:.25rem}
#out{white-space:pre-wrap;margin-top:1rem;padding:1rem;border:1px solid #ccc;border-radius:4px;min-height:3rem}
button{margin-top:.75rem;width:auto;padding:.5rem 1.25rem;cursor:pointer}
</style>
</head>
<body>
<h1>AI Chat</h1>
<p>No login required. Models come from <code>VK_AVAILABLE_LLM_MODELS</code> when the platform injects it.</p>
<label for="model">Model</label>
<select id="model">""" + opts + """
</select>
<label for="msg">Message</label>
<textarea id="msg" placeholder="Ask something…"></textarea>
<button id="send" type="button">Send</button>
<div id="out"></div>
<script>
const modelEl=document.getElementById("model");
const msgEl=document.getElementById("msg");
const outEl=document.getElementById("out");
const sendBtn=document.getElementById("send");
sendBtn.onclick=async()=>{
  const message=msgEl.value.trim();
  if(!message)return;
  outEl.textContent="…";
  sendBtn.disabled=true;
  try{
    const r=await fetch("/chat",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({message,model:modelEl.value})});
    const data=await r.json().catch(()=>({}));
    if(!r.ok){outEl.textContent=data.error||r.statusText;return;}
    outEl.textContent=(data.model?data.model+": ":"")+(data.reply||"");
  }catch(e){outEl.textContent=String(e);}
  finally{sendBtn.disabled=false;}
};
</script>
</body>
</html>""";
    }

    // =========================================================================
    // 3) Postgres, Redis, MinIO — injected when components are linked
    // =========================================================================
    //
    // Tables, columns, and seed INSERTs: use Flyway or Liquibase in-app — do not request
    // cluster-external DB access.
    //
    // NOTE: JDBC requires jdbc:postgresql:// — VibeHub injects postgresql:// as DATABASE_URL.
    //
    // REDIS_URL: shared sessions + TTL on every key. Redis logical databases (db 0–15)
    // isolate keyspaces. Platform REDIS_URL uses db 0. Optional REDIS_DB_NUM (user-set on
    // your service deployment env, not platform-injected) selects another db index.

    static String jdbcUrl(String dsn) {
        if (dsn.startsWith("postgresql://") || dsn.startsWith("postgres://")) {
            return "jdbc:" + dsn;
        }
        return dsn;
    }

    static String redisUrlWithDb(String raw) {
        String db = System.getenv("REDIS_DB_NUM");
        if (db == null || db.isBlank()) return raw;
        if (raw.matches("redis(s)?://[^/]+/\\d+.*")) return raw;
        return raw.replaceAll("/?$", "") + "/" + db.trim();
    }

    static String ssoStatus() {
        return VibehubAuth.load().enabled() ? "enabled" : "not linked";
    }

    static String componentStatusBlock() {
        String pg = pingPostgres();
        String rd = pingRedis();
        String df = pingDragonfly();
        String mn = pingMinIO();
        String sw = smokeS3("SEAWEEDFS");
        String rf = smokeS3("RUSTFS");
        log.info("components: postgres={} redis={} dragonfly={} minio={} seaweedfs={} rustfs={}", pg, rd, df, mn, sw, rf);
        return "postgres:  " + pg + "\n"
                + "redis:     " + rd + "\n"
                + "dragonfly: " + df + "\n"
                + "minio:     " + mn + "\n"
                + "seaweedfs: " + sw + "\n"
                + "rustfs:    " + rf + "\n";
    }

    static String landingText() {
        return "Welcome — public landing page (no login required).\n"
                + "sso:      " + ssoStatus() + "\n"
                + componentStatusBlock()
                + "mail:     " + mailStatus() + "\n"
                + "AI chat: /chat\n"
                + "Send a test mail: POST /mail/test {\"to\": \"you@example.com\"}\n"
                + "Sign in: /login\n"
                + "Set APP_AUTH_MODE=gate to require login before any page.\n";
    }

    // =========================================================================
    // 4) Mail — platform mail gateway via injected per-service credential
    // =========================================================================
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

    static String mailStatus() {
        String token = System.getenv("VK_MAIL_TOKEN");
        return (token == null || token.isBlank()) ? "not linked" : "ok";
    }

    static Map<String, Object> sendMail(ObjectMapper mapper, List<String> to, String subject, String text)
            throws Exception {
        String apiUrl = System.getenv("VK_MAIL_API_URL");
        String token = System.getenv("VK_MAIL_TOKEN");
        if (apiUrl == null || apiUrl.isBlank() || token == null || token.isBlank()) {
            throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "mail disabled — VK_MAIL_TOKEN not set");
        }
        String payload = mapper.writeValueAsString(Map.of("to", to, "subject", subject, "text", text));
        HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).build();
        HttpResponse<String> resp = client.send(
                HttpRequest.newBuilder(URI.create(apiUrl))
                        .header("Authorization", "Bearer " + token)
                        .header("Content-Type", "application/json")
                        .POST(HttpRequest.BodyPublishers.ofString(payload))
                        .timeout(Duration.ofSeconds(10))
                        .build(),
                HttpResponse.BodyHandlers.ofString());
        if (resp.statusCode() != 202) {
            throw new ResponseStatusException(HttpStatus.BAD_GATEWAY, "mail send failed: status " + resp.statusCode());
        }
        JsonNode body = mapper.readTree(resp.body());
        log.info("mail: queued queue_id={}", body.path("data").path("queue_id").asText(""));
        return mapper.convertValue(body.path("data"), Map.class);
    }

    static String pingPostgres() {
        String dsn = System.getenv("DATABASE_URL");
        if (dsn == null || dsn.isBlank()) return "not linked";
        try (var conn = DriverManager.getConnection(jdbcUrl(dsn))) {
            try (var st = conn.createStatement()) {
                st.execute("""
                    CREATE TABLE IF NOT EXISTS vibehub_smoke (
                        id smallint PRIMARY KEY,
                        note text NOT NULL,
                        touched_at timestamptz NOT NULL
                    )""");
                st.execute("""
                    INSERT INTO vibehub_smoke (id, note, touched_at) VALUES (1, 'sample', now())
                    ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.note, touched_at = now()""");
                try (var rs = st.executeQuery("SELECT note FROM vibehub_smoke WHERE id = 1")) {
                    if (!rs.next() || !"sample".equals(rs.getString(1))) {
                        return "error: unexpected smoke row";
                    }
                }
            }
            return "ok (r/w)";
        } catch (Exception ex) {
            return "error: " + ex.getMessage();
        }
    }

    static String smokeRedisKv(Jedis jedis, String key) {
        String val = Instant.now().toString();
        jedis.setex(key, 120, val);
        String got = jedis.get(key);
        if (!val.equals(got)) return "error: smoke mismatch";
        return "ok (r/w)";
    }

    static String pingRedis() {
        String raw = System.getenv("REDIS_URL");
        if (raw == null || raw.isBlank()) return "not linked";
        // Pass timeouts to the constructor — setConnectionTimeoutMillis after connect is too late.
        // A fresh Jedis connection (and hostname resolution) is opened on every call, so a
        // linked Redis pod's restart — which changes that pod's IP, not this hostname — never
        // leaves this smoke check holding a stale address.
        try (var jedis = new Jedis(URI.create(redisUrlWithDb(raw)), 3000, 3000)) {
            return smokeRedisKv(jedis, "vibehub:smoke:redis");
        } catch (Exception ex) {
            return "error: " + ex.getMessage();
        }
    }

    /** Dragonfly speaks Redis protocol; env is DRAGONFLY_URL (can link alongside Redis). */
    static String pingDragonfly() {
        String raw = System.getenv("DRAGONFLY_URL");
        if (raw == null || raw.isBlank()) return "not linked";
        try (var jedis = new Jedis(URI.create(raw), 3000, 3000)) {
            return smokeRedisKv(jedis, "vibehub:smoke:dragonfly");
        } catch (Exception ex) {
            return "error: " + ex.getMessage();
        }
    }

    static String pingMinIO() {
        String host = System.getenv("MINIO_ENDPOINT");
        if (host == null || host.isBlank()) return "not linked";
        String port = Optional.ofNullable(System.getenv("MINIO_PORT")).orElse("9000");
        String scheme = "true".equalsIgnoreCase(System.getenv("MINIO_USE_SSL")) ? "https" : "http";
        String url = scheme + "://" + host + ":" + port + "/minio/health/live";
        try {
            HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(3)).build();
            HttpResponse<Void> resp = client.send(
                    HttpRequest.newBuilder(URI.create(url)).GET().timeout(Duration.ofSeconds(3)).build(),
                    HttpResponse.BodyHandlers.discarding());
            if (resp.statusCode() != 200) return "error: status " + resp.statusCode();
        } catch (Exception ex) {
            return "error: " + ex.getMessage();
        }
        String bucket = System.getenv("MINIO_BUCKET");
        return bucket == null || bucket.isBlank() ? "ok" : "ok (bucket=" + bucket + ")";
    }

    // SEAWEEDFS_* / RUSTFS_* — SeaweedFS / RustFS object storage (S3 API).
    //
    // Same six keys as MinIO under a vendor prefix: <P>_ENDPOINT, <P>_PORT, <P>_USE_SSL,
    // <P>_ACCESS_KEY, <P>_SECRET_KEY, <P>_BUCKET. Prefixes differ on purpose so several stores
    // can be linked to one service. Real apps should use an S3 SDK (AWS SDK v2
    // S3Client.builder().endpointOverride(uri).forcePathStyle(true), region us-east-1); this
    // smoke signs requests by hand (AWS SigV4) only to keep the sample dependency-free.
    //
    // Smoke: create the bucket if missing (RustFS does not create it; SeaweedFS does), then
    // PUT and GET one small object under vibehub-smoke/. Path-style URLs — in-cluster DNS has
    // no per-bucket virtual hosts.
    static String smokeS3(String prefix) {
        String endpoint = System.getenv(prefix + "_ENDPOINT");
        if (endpoint == null || endpoint.isBlank()) return "not linked";
        String port = System.getenv(prefix + "_PORT");
        String host = port == null || port.isBlank() ? endpoint : endpoint + ":" + port;
        String scheme = "true".equalsIgnoreCase(System.getenv(prefix + "_USE_SSL")) ? "https" : "http";
        String accessKey = Objects.requireNonNullElse(System.getenv(prefix + "_ACCESS_KEY"), "");
        String secretKey = Objects.requireNonNullElse(System.getenv(prefix + "_SECRET_KEY"), "");
        String bucket = Objects.requireNonNullElse(System.getenv(prefix + "_BUCKET"), "");
        try {
            HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(3)).build();
            // CreateBucket is idempotent here: 409 BucketAlreadyOwnedByYou counts as success.
            HttpResponse<String> mk = s3Send(client, scheme, host, accessKey, secretKey, "PUT", "/" + bucket, new byte[0]);
            if (mk.statusCode() != 200 && mk.statusCode() != 409) return "error: create bucket status " + mk.statusCode();
            String key = "/" + bucket + "/vibehub-smoke/" + prefix.toLowerCase(Locale.ROOT) + ".txt";
            String val = Instant.now().toString();
            HttpResponse<String> put = s3Send(client, scheme, host, accessKey, secretKey, "PUT", key,
                    val.getBytes(StandardCharsets.UTF_8));
            if (put.statusCode() != 200) return "error: put status " + put.statusCode();
            HttpResponse<String> get = s3Send(client, scheme, host, accessKey, secretKey, "GET", key, new byte[0]);
            if (get.statusCode() != 200) return "error: get status " + get.statusCode();
            return val.equals(get.body()) ? "ok (r/w)" : "error: smoke mismatch";
        } catch (Exception ex) {
            return "error: " + ex.getMessage();
        }
    }

    static HttpResponse<String> s3Send(HttpClient client, String scheme, String host, String accessKey, String secretKey,
                                       String method, String path, byte[] body) throws Exception {
        String amzDate = java.time.format.DateTimeFormatter.ofPattern("yyyyMMdd'T'HHmmss'Z'")
                .withZone(java.time.ZoneOffset.UTC).format(Instant.now());
        String day = amzDate.substring(0, 8);
        String payloadHash = sha256Hex(body);
        String signedHeaders = "host;x-amz-content-sha256;x-amz-date";
        String canonical = String.join("\n", method, path, "", "host:" + host, "x-amz-content-sha256:" + payloadHash,
                "x-amz-date:" + amzDate, "", signedHeaders, payloadHash);
        String scope = day + "/us-east-1/s3/aws4_request";
        String toSign = String.join("\n", "AWS4-HMAC-SHA256", amzDate, scope,
                sha256Hex(canonical.getBytes(StandardCharsets.UTF_8)));
        byte[] signingKey = ("AWS4" + secretKey).getBytes(StandardCharsets.UTF_8);
        for (String part : new String[] {day, "us-east-1", "s3", "aws4_request"}) {
            signingKey = hmacSha256(signingKey, part);
        }
        String signature = HexFormat.of().formatHex(hmacSha256(signingKey, toSign));
        HttpRequest.BodyPublisher publisher = "GET".equals(method)
                ? HttpRequest.BodyPublishers.noBody()
                : HttpRequest.BodyPublishers.ofByteArray(body);
        HttpRequest req = HttpRequest.newBuilder(URI.create(scheme + "://" + host + path))
                .method(method, publisher)
                .timeout(Duration.ofSeconds(5))
                .header("x-amz-content-sha256", payloadHash)
                .header("x-amz-date", amzDate)
                .header("Authorization", "AWS4-HMAC-SHA256 Credential=" + accessKey + "/" + scope
                        + ", SignedHeaders=" + signedHeaders + ", Signature=" + signature)
                .build();
        return client.send(req, HttpResponse.BodyHandlers.ofString());
    }

    static byte[] hmacSha256(byte[] key, String data) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        return mac.doFinal(data.getBytes(StandardCharsets.UTF_8));
    }

    static String sha256Hex(byte[] data) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(data));
    }

    @Bean
    WebMvcConfigurer loginInterceptor(VibehubAuth auth, RestClient.Builder builder, ObjectMapper mapper) {
        // Health/readiness probes MUST bypass SSO auth — when auth_required=true,
        // unauthenticated probe requests redirected to login leave the pod NotReady.
        //
        // Cross-origin SPAs send OPTIONS pre-flight before API calls — bypass SSO here too,
        // then configure CORS headers via addCorsMappings (allowed origins, methods, headers).
        RestClient restClient = builder.build();
        return new WebMvcConfigurer() {
            @Override
            public void addInterceptors(InterceptorRegistry registry) {
                registry.addInterceptor(new HandlerInterceptor() {
                    @Override
                    public boolean preHandle(HttpServletRequest req, HttpServletResponse res, Object handler)
                            throws Exception {
                        String path = req.getRequestURI();
                        // CORS pre-flight must bypass SSO — configure Allow-* headers separately.
                        if ("OPTIONS".equalsIgnoreCase(req.getMethod())) return true;
                        // Bypass SSO for Kubernetes probes (see ApiController probes).
                        if (path.equals("/healthz") || path.equals("/readyz")) return true;
                        if (path.equals("/login") || path.equals("/logout")) return true;
                        if (isPublicPath(path, req.getMethod())) return true;
                        if (!auth.enabled()) {
                            req.setAttribute("user", new User("local", "local", "local@dev"));
                            return true;
                        }
                        String code = req.getParameter("code");
                        if (code != null && !code.isBlank()) {
                            try {
                                MultiValueMap<String, String> body = new LinkedMultiValueMap<>();
                                body.add("code", code);
                                ResponseEntity<String> tokenResp = restClient.post()
                                        .uri(auth.tokenUrl())
                                        .contentType(MediaType.APPLICATION_FORM_URLENCODED)
                                        .body(body)
                                        .retrieve()
                                        .toEntity(String.class);
                                if (!tokenResp.getStatusCode().is2xxSuccessful()) {
                                    res.sendError(HttpServletResponse.SC_UNAUTHORIZED, "login failed");
                                    return false;
                                }
                                JsonNode identity = mapper.readTree(tokenResp.getBody());
                                User user = new User(identity.path("user_key").asText(""), identity.path("sub").asText(""), identity.path("email").asText(""));
                                if (user.userKey().isEmpty()) { // never fall back to email / bare sub
                                    res.sendError(HttpServletResponse.SC_UNAUTHORIZED, "login failed");
                                    return false;
                                }
                                log.info("sso: session started user_key={} idp={}", user.userKey(), identity.path("idp_label").asText(""));
                                setSession(res, user);
                                res.sendRedirect(auth.appUrl() + path);
                                return false;
                            } catch (Exception ex) {
                                log.warn("sso: token exchange failed: {}", ex.getMessage());
                                res.sendError(HttpServletResponse.SC_UNAUTHORIZED, "login failed");
                                return false;
                            }
                        }
                        Optional<User> user = currentUser(req);
                        if (user.isEmpty()) {
                            String returnTo = auth.appUrl() + req.getRequestURI()
                                    + (req.getQueryString() != null ? "?" + req.getQueryString() : "");
                            res.sendRedirect(auth.loginUrl(returnTo));
                            return false;
                        }
                        req.setAttribute("user", user.get());
                        return true;
                    }
                });
            }
        };
    }
}

@RestController
class ApiController {

    private static final Logger log = LoggerFactory.getLogger(ApiController.class);

    // Beans come in through the constructor. Do NOT declare them as handler-method parameters:
    // Spring MVC would treat such a parameter as a model attribute and build a fresh instance
    // from request parameters instead of injecting the configured bean.
    private final Application.VibehubAuth auth;
    private final Application.AiConfig ai;
    private final ObjectMapper mapper;

    ApiController(Application.VibehubAuth auth, Application.AiConfig ai, ObjectMapper mapper) {
        this.auth = auth;
        this.ai = ai;
        this.mapper = mapper;
    }

    // Register /healthz and /readyz without auth (loginInterceptor skips these paths).
    @GetMapping({"/healthz", "/readyz"})
    String probes() {
        return "ok";
    }

    @GetMapping("/login")
    void login(HttpServletResponse response) throws java.io.IOException {
        if (!auth.enabled()) {
            response.sendRedirect("/app");
            return;
        }
        response.sendRedirect(auth.loginUrl(auth.appUrl() + "/app"));
    }

    @GetMapping("/logout")
    void logout(HttpServletRequest req, HttpServletResponse response) throws java.io.IOException {
        Application.currentUser(req).ifPresent(u -> log.info("sso: logout email={}", u.email()));
        Application.clearSession(response);
        response.sendRedirect("/");
    }

    @GetMapping("/")
    Object home(HttpServletRequest req, HttpServletResponse response) throws java.io.IOException {
        if ("gate".equals(Application.authMode())) {
            Application.User user = (Application.User) req.getAttribute("user");
            return dashboard(user);
        }
        if (Application.currentUser(req).isPresent()) {
            response.sendRedirect("/app");
            return null;
        }
        return Application.landingText();
    }

    @GetMapping(value = "/chat", produces = MediaType.TEXT_HTML_VALUE)
    String chatPage() {
        return Application.chatPageHtml(ai);
    }

    @GetMapping("/app")
    Map<String, Object> app(HttpServletRequest req) {
        Application.User user = (Application.User) req.getAttribute("user");
        return dashboard(user);
    }

    private Map<String, Object> dashboard(Application.User user) {
        String pg = Application.pingPostgres();
        String rd = Application.pingRedis();
        String df = Application.pingDragonfly();
        String mn = Application.pingMinIO();
        String sw = Application.smokeS3("SEAWEEDFS");
        String rf = Application.smokeS3("RUSTFS");
        log.info("app: user={} postgres={} redis={} dragonfly={} minio={} seaweedfs={} rustfs={}",
                user.email(), pg, rd, df, mn, sw, rf);
        // Map.of caps at 10 pairs — ofEntries keeps the dashboard open to more components.
        return Map.ofEntries(
                Map.entry("signed_in_as", user.email()),
                Map.entry("ai_model", ai.model()),
                Map.entry("ai_models", ai.available()),
                Map.entry("sso", Application.ssoStatus()),
                Map.entry("postgres", pg),
                Map.entry("redis", rd),
                Map.entry("dragonfly", df),
                Map.entry("minio", mn),
                Map.entry("seaweedfs", sw),
                Map.entry("rustfs", rf),
                Map.entry("mail", Application.mailStatus()),
                Map.entry("logout", "/logout"));
    }

    @PostMapping("/mail/test")
    Map<String, Object> mailTest(@RequestBody Map<String, String> body) throws Exception {
        String to = Optional.ofNullable(body.get("to")).orElse("").trim();
        if (to.isBlank()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "to is required");
        }
        Map<String, Object> data = Application.sendMail(mapper, List.of(to), "VibeHub sample: test mail",
                "This is a test email sent via the platform mail gateway.");
        return Map.of("data", data);
    }

    @PostMapping("/chat")
    Map<String, Object> chat(@RequestBody Map<String, String> body) {
        if (ai.client() == null) {
            throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "AI disabled — VK_LLM_API_KEY not set");
        }
        String msg = Optional.ofNullable(body.get("message")).orElse("").trim();
        if (msg.isBlank()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "message is required");
        }
        String model = Application.resolveModel(body.get("model"), ai);
        try {
            ChatCompletion resp = ai.client().chat().completions().create(
                    ChatCompletionCreateParams.builder()
                            .model(model)
                            .maxCompletionTokens(256)
                            .addSystemMessage("You are a concise assistant.")
                            .addUserMessage(msg)
                            .build());
            String reply = resp.choices().isEmpty() ? "" : resp.choices().get(0).message().content().orElse("");
            return Map.of("model", resp.model(), "reply", reply, "total_tokens", 0);
        } catch (Exception ex) {
            log.error("ai completion failed", ex);
            throw new ResponseStatusException(HttpStatus.BAD_GATEWAY, "AI request failed");
        }
    }
}

// java -jar app.jar  — default PORT 8080 (java-maven skillset)

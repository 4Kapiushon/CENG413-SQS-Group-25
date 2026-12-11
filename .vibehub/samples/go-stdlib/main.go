// VibeHub integration sample — one file, five platform integrations.
//
// This single main.go demonstrates everything a typical vibe-coder app needs
// from VibeHub, with the tricky parts spelled out in comments:
//
//   1) SSO login via the platform auth proxy   — VK_AUTH_URL, VK_AUTH_PATH, VK_APP_URL
//   2) AI chat via the platform AI gateway      — VK_LLM_API_KEY, VK_LLM_BASE_URL, VK_AVAILABLE_LLM_MODELS
//   3) Postgres + Redis + Dragonfly + object storage platform components — DATABASE_URL, REDIS_URL,
//      DRAGONFLY_URL, MINIO_*, SEAWEEDFS_*, RUSTFS_*
//      Landing/dashboard status runs a tiny write→read smoke (returns "ok (r/w)"); probes stay lightweight.
//   4) Mail via the platform mail gateway       — VK_MAIL_API_URL, VK_MAIL_USER, VK_MAIL_TOKEN
//
// GOLDEN RULE: every VK_*, DATABASE_URL, REDIS_URL, DRAGONFLY_URL, MINIO_*, SEAWEEDFS_* and RUSTFS_*
// value is INJECTED BY THE
// PLATFORM at deploy time. You never hardcode them and never commit them.
// Locally you may put them in a .env.local (git-ignored) file for testing.
//
// DEBUGGING — write to stdout with log.Printf (never log secrets).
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

package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/redis/go-redis/v9"
	openai "github.com/sashabaranov/go-openai"
)

// ============================================================================
// 1) SSO — the platform does LOGIN ONLY. Your app owns AUTHORIZATION.
// ============================================================================
//
// Responsibility split — read this before writing any auth code:
//
//   VibeHub auth proxy  ->  branded login page, the whole OIDC/PKCE dance with
//                           the configured SSO provider (e.g. Microsoft), the
//                           callback, and a ONE-TIME ?code= handed back to you.
//
//   YOUR APPLICATION    ->  exchange that code for the user's identity, create
//                           your OWN session (cookie/JWT/store), AND decide who
//                           is allowed to do what. Authorization is 100% yours.
//
// Two things people get wrong:
//   * The edge gateway does NOT protect your routes. Setting auth_required=true
//     only injects the VK_AUTH_* env vars below and documents intent — YOUR
//     middleware must enforce login on every protected route.
//   * "Logged in" != "allowed". The platform tells you WHO the user is; deciding
//     WHAT they may do (roles, ownership, tenant scoping) is your app's job.

const sessionCookie = "app_session"

// outboundHTTP carries all server-to-server HTTP (SSO token exchange, MinIO ping, S3 smoke).
// Do not mutate http.DefaultClient — DefaultClient has no overall timeout.
var outboundHTTP = &http.Client{Timeout: 10 * time.Second}

type vibehubAuth struct {
	enabled  bool
	authURL  string // VK_AUTH_URL  — platform auth proxy base, e.g. https://api.vibehub.io
	authPath string // VK_AUTH_PATH — "{project_id}/{service_slug}", used VERBATIM (never split/encode)
	appURL   string // VK_APP_URL   — this service's public URL, used to build absolute return_to
}

func loadAuth() *vibehubAuth {
	a := &vibehubAuth{
		authURL:  strings.TrimRight(os.Getenv("VK_AUTH_URL"), "/"),
		authPath: strings.Trim(os.Getenv("VK_AUTH_PATH"), "/"),
		appURL:   strings.TrimRight(os.Getenv("VK_APP_URL"), "/"),
	}
	// All three are injected together when auth_required=true. If any is missing
	// (e.g. local dev), we run without SSO so the app is still usable.
	a.enabled = a.authURL != "" && a.authPath != "" && a.appURL != ""
	return a
}

// loginURL sends the browser to the platform login page. Note VK_AUTH_PATH is
// used verbatim; only return_to is URL-encoded. return_to MUST be an absolute
// URL under VK_APP_URL (open-redirect protection on the platform side).
func (a *vibehubAuth) loginURL(returnTo string) string {
	return fmt.Sprintf("%s/auth/%s/login?return_to=%s",
		a.authURL, a.authPath, url.QueryEscape(returnTo))
}

// tokenURL is the server-to-server endpoint where we exchange the one-time code.
func (a *vibehubAuth) tokenURL() string {
	return fmt.Sprintf("%s/auth/%s/token", a.authURL, a.authPath)
}

type user struct {
	// UserKey is "{idp_id}:{sub}" — unique across ALL identity providers the
	// platform serves. Use THIS (opaque string) as the primary key of your users
	// and authorization records. Sub alone is only unique inside one IdP, and
	// email is not an identifier: the same address can exist in two organisations.
	UserKey string `json:"user_key"`
	IdpID   string `json:"idp_id"`    // immutable id of the IdP the user signed in through
	IdpName string `json:"idp_label"` // display only (e.g. "Microsoft (ATP)") — may be renamed
	Sub     string `json:"sub"`       // unique only per IdP — do not key on it by itself
	Email   string `json:"email"`
	Name    string `json:"name"`
}

// requireLogin is the middleware that protects a route. This is where YOUR app
// enforces "must be logged in". Authorization (role checks) happens after.
func (a *vibehubAuth) requireLogin(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if !a.enabled {
			next(w, r) // SSO disabled locally — treat as anonymous dev user
			return
		}

		// Step A: the browser came back from the platform with a one-time ?code=.
		// Exchange it (server-side) for the user identity and start our session.
		if code := r.URL.Query().Get("code"); code != "" {
			u, err := a.exchange(r.Context(), code)
			if err != nil {
				log.Printf("sso: token exchange failed: %v", err)
				http.Error(w, "login failed", http.StatusUnauthorized)
				return
			}
			if u.UserKey == "" { // never fall back to email / bare sub
				log.Printf("sso: token response without user_key")
				http.Error(w, "login failed", http.StatusUnauthorized)
				return
			}
			log.Printf("sso: session started user_key=%s idp=%s", u.UserKey, u.IdpName)
			setSession(w, u)                                           // OUR session — our cookie, our rules
			http.Redirect(w, r, a.appURL+r.URL.Path, http.StatusFound) // drop ?code=
			return
		}

		// Step B: no session yet -> bounce to the platform login page.
		if _, ok := currentUser(r); !ok {
			returnTo := a.appURL + r.URL.RequestURI()
			log.Printf("sso: redirecting to login path=%s", r.URL.Path)
			http.Redirect(w, r, a.loginURL(returnTo), http.StatusFound)
			return
		}

		next(w, r)
	}
}

// exchange trades the one-time code for the user's identity (server-to-server).
func (a *vibehubAuth) exchange(ctx context.Context, code string) (user, error) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(
		ctx, http.MethodPost, a.tokenURL(), strings.NewReader(url.Values{"code": {code}}.Encode()),
	)
	if err != nil {
		return user{}, err
	}
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	resp, err := outboundHTTP.Do(req)
	if err != nil {
		return user{}, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return user{}, fmt.Errorf("token exchange status %d", resp.StatusCode)
	}
	var u user
	if err := json.NewDecoder(resp.Body).Decode(&u); err != nil {
		return user{}, err
	}
	return u, nil
}

// --- App session + AUTHORIZATION (your responsibility) ----------------------
//
// The two functions below are deliberately simple. In a real app you would sign
// the cookie / use a JWT / server-side store. The important part is the comment
// on requireRole: the platform never does this for you.
//
// Pods are ephemeral and often run in multiple replicas. In-memory sessions kept
// inside the app process are lost on restart/rollout and behave inconsistently
// after scale-up (each replica has its own memory). When REDIS_URL is linked,
// prefer server-side sessions there — all replicas share the same store, so login
// state stays consistent. Store only a random session id in the cookie; keep
// user_key/roles in Redis with a TTL (EXPIRE / SET ... EX) — never omit TTL on session keys.
// Otherwise use a signed JWT or Postgres-backed sessions — Redis is optional, not required.

func setSession(w http.ResponseWriter, u user) {
	// DEMO ONLY: store the email in a plain cookie. In production, sign it
	// (HMAC) or use a JWT / server-side session so it cannot be forged.
	http.SetCookie(w, &http.Cookie{Name: sessionCookie, Value: u.Email, Path: "/", HttpOnly: true})
}

func currentUser(r *http.Request) (user, bool) {
	c, err := r.Cookie(sessionCookie)
	if err != nil || c.Value == "" {
		return user{}, false
	}
	return user{Email: c.Value}, true
}

// requireRole is where AUTHORIZATION lives — this is YOUR code, not the platform's.
// The platform told you WHO the user is (via SSO); deciding WHAT they may do is
// entirely up to your app. Map identities to roles from your own DB / config.
func requireRole(role string, next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		u, _ := currentUser(r)
		// Key role assignments on u.UserKey (never email, never bare sub): with several
		// SSO providers the same email/sub can belong to different people.
		if !appHasRole(u, role) { // <-- your own rule; e.g. look up u.UserKey in your DB
			log.Printf("authz: forbidden role=%s email=%s", role, u.Email)
			http.Error(w, "forbidden — your app decides authorization", http.StatusForbidden)
			return
		}
		next(w, r)
	}
}

func appHasRole(u user, role string) bool {
	// Replace with a real lookup (DB table, tenant membership, etc.).
	// Returning true here just keeps the sample runnable.
	_ = u
	_ = role
	return true
}

// --- Public vs gated UX (your product choice) --------------------------------
//
// APP_AUTH_MODE (user-set on your service env, not platform-injected):
//   landing (default) — "/" and "/chat" are public; "/app" requires SSO.
//   gate              — no anonymous pages except "/chat"; "/" sends unauthenticated users to login.
//
// /login  — starts platform SSO (return_to=/app). /logout — clears your session cookie.

func authMode() string {
	if strings.EqualFold(os.Getenv("APP_AUTH_MODE"), "gate") {
		return "gate"
	}
	return "landing"
}

func clearSession(w http.ResponseWriter) {
	http.SetCookie(w, &http.Cookie{Name: sessionCookie, Value: "", Path: "/", HttpOnly: true, MaxAge: -1})
}

func loginRedirect(auth *vibehubAuth, w http.ResponseWriter, r *http.Request) {
	if !auth.enabled {
		http.Redirect(w, r, "/app", http.StatusFound)
		return
	}
	http.Redirect(w, r, auth.loginURL(auth.appURL+"/app"), http.StatusFound)
}

func writeDashboard(w http.ResponseWriter, r *http.Request, u user, ai *aiConfig, auth *vibehubAuth, redisClient *redis.Client, redisErr error, dfClient *redis.Client, dfErr error) {
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	log.Printf("app: user=%s", u.Email)
	fmt.Fprintf(w, "signed in as: %s\n", u.Email)
	fmt.Fprintf(w, "ai model:     %s\n", ai.model)
	fmt.Fprintf(w, "ai models:    %v\n", ai.available)
	fmt.Fprintf(w, "sso:          %s\n", ssoStatus(auth))
	fmt.Fprint(w, formatComponentStatus(ctx, redisClient, redisErr, dfClient, dfErr))
	fmt.Fprintf(w, "mail:         %s\n", mailStatus())
	fmt.Fprintf(w, "logout:       /logout\n")
}

func ssoStatus(auth *vibehubAuth) string {
	if auth.enabled {
		return "enabled"
	}
	return "not linked"
}

func formatComponentStatus(ctx context.Context, redisClient *redis.Client, redisErr error, dfClient *redis.Client, dfErr error) string {
	pg := pingPostgres(ctx)
	rd := pingRedis(ctx, redisClient, redisErr)
	df := pingDragonfly(ctx, dfClient, dfErr)
	mn := pingMinIO(ctx)
	sw := smokeS3(ctx, "SEAWEEDFS")
	rf := smokeS3(ctx, "RUSTFS")
	log.Printf("components: postgres=%s redis=%s dragonfly=%s minio=%s seaweedfs=%s rustfs=%s", pg, rd, df, mn, sw, rf)
	var b strings.Builder
	fmt.Fprintf(&b, "postgres:  %s\n", pg)
	fmt.Fprintf(&b, "redis:     %s\n", rd)
	fmt.Fprintf(&b, "dragonfly: %s\n", df)
	fmt.Fprintf(&b, "minio:     %s\n", mn)
	fmt.Fprintf(&b, "seaweedfs: %s\n", sw)
	fmt.Fprintf(&b, "rustfs:    %s\n", rf)
	return b.String()
}

func writeLanding(w http.ResponseWriter, r *http.Request, auth *vibehubAuth, redisClient *redis.Client, redisErr error, dfClient *redis.Client, dfErr error) {
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	fmt.Fprint(w, "Welcome — public landing page (no login required).\n")
	fmt.Fprintf(w, "sso:      %s\n", ssoStatus(auth))
	fmt.Fprint(w, formatComponentStatus(ctx, redisClient, redisErr, dfClient, dfErr))
	fmt.Fprintf(w, "mail:     %s\n", mailStatus())
	fmt.Fprint(w, "AI chat: /chat\n")
	fmt.Fprint(w, "Send a test mail: POST /mail/test {\"to\": \"you@example.com\"}\n")
	fmt.Fprint(w, "Sign in: /login\n")
	fmt.Fprint(w, "Set APP_AUTH_MODE=gate to require login before any page.\n")
}

// ============================================================================
// 2) AI — call the platform AI gateway with the injected virtual key.
// ============================================================================
//
// The platform injects three env vars when you attach an AI key to the service:
//
//   VK_LLM_API_KEY          (required) your virtual key. Budget-capped and
//                           rate-limited per service by the platform.
//   VK_LLM_BASE_URL         (recommended) the gateway URL, e.g. http://litellm:4000/v1.
//                           Point your OpenAI-compatible client at this and all
//                           traffic is metered + governed by the platform. If you
//                           leave it empty you would talk to OpenAI directly.
//   VK_AVAILABLE_LLM_MODELS (optional, but very useful) a JSON array of the model
//                           names the platform currently supports for THIS key,
//                           e.g. ["claude-sonnet","gpt-4o","gpt-4o-mini"].
//
// About VK_AVAILABLE_LLM_MODELS — this is the usual source of friction:
//   * It is NOT required for AI to work. If it is empty, just use whatever model
//     name you were told to use.
//   * When present, it is the authoritative list of models you may call with this
//     key. Picking a model NOT in this list will fail at the gateway. So: read
//     this array, show it to the user / pick from it, and never hardcode a model
//     name that might not be enabled.
//   * The platform keeps this list fresh; treat it as "these are my choices".

type aiConfig struct {
	apiKey    string
	baseURL   string
	model     string   // desired model (VK_LLM_MODEL or your own default)
	available []string // parsed VK_AVAILABLE_LLM_MODELS
}

func loadAI() *aiConfig {
	c := &aiConfig{
		apiKey:  os.Getenv("VK_LLM_API_KEY"),
		baseURL: os.Getenv("VK_LLM_BASE_URL"),
		model:   os.Getenv("VK_LLM_MODEL"), // your app may set its own default instead
	}

	// Parse the JSON array of platform-supported models, if provided.
	if raw := os.Getenv("VK_AVAILABLE_LLM_MODELS"); raw != "" {
		if err := json.Unmarshal([]byte(raw), &c.available); err != nil {
			log.Printf("ai: VK_AVAILABLE_LLM_MODELS is not valid JSON, ignoring: %v", err)
		}
	}

	// Model selection: if we have a supported list, make sure our choice is in it.
	// If not, fall back to the first supported model instead of failing at runtime.
	if len(c.available) > 0 {
		if c.model == "" || !contains(c.available, c.model) {
			log.Printf("ai: model %q not in VK_AVAILABLE_LLM_MODELS %v — using %q",
				c.model, c.available, c.available[0])
			c.model = c.available[0]
		}
	} else if c.model == "" {
		c.model = "gpt-4o-mini" // last-resort default when the platform gave no hint
	}
	return c
}

func contains(list []string, v string) bool {
	for _, x := range list {
		if x == v {
			return true
		}
	}
	return false
}

// resolveModel picks the model for a chat request. When VK_AVAILABLE_LLM_MODELS is set,
// only names from that list are accepted; otherwise the client may pass any model name.
func resolveModel(requested string, c *aiConfig) string {
	requested = strings.TrimSpace(requested)
	if requested != "" {
		if len(c.available) == 0 || contains(c.available, requested) {
			return requested
		}
	}
	return c.model
}

func chatModels(c *aiConfig) []string {
	if len(c.available) > 0 {
		return c.available
	}
	return []string{c.model}
}

func chatPageHTML(c *aiConfig) string {
	var opts strings.Builder
	for _, m := range chatModels(c) {
		sel := ""
		if m == c.model {
			sel = " selected"
		}
		fmt.Fprintf(&opts, `<option value="%s"%s>%s</option>`, m, sel, m)
	}
	return `<!DOCTYPE html>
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
<select id="model">` + opts.String() + `</select>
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
</html>`
}

// newAIClient builds an OpenAI-compatible client. Setting BaseURL to
// VK_LLM_BASE_URL is what routes the call through the platform AI gateway.
func newAIClient(c *aiConfig) *openai.Client {
	cfg := openai.DefaultConfig(c.apiKey)
	if c.baseURL != "" {
		cfg.BaseURL = c.baseURL // <-- go through the platform gateway (metered + capped)
	}
	return openai.NewClientWithConfig(cfg)
}

// chatHandler answers POST /chat with a single completion (public — no SSO required).
func chatHandler(client *openai.Client, c *aiConfig) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if c.apiKey == "" {
			http.Error(w, "AI disabled — VK_LLM_API_KEY not set", http.StatusServiceUnavailable)
			return
		}
		var body struct {
			Message string `json:"message"`
			Model   string `json:"model"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil || strings.TrimSpace(body.Message) == "" {
			http.Error(w, "message is required", http.StatusBadRequest)
			return
		}
		model := resolveModel(body.Model, c)

		ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
		defer cancel()

		resp, err := client.CreateChatCompletion(ctx, openai.ChatCompletionRequest{
			Model:               model,
			MaxCompletionTokens: 256, // cost guardrail — gpt-5*/o-series reject MaxTokens
			Messages: []openai.ChatCompletionMessage{
				{Role: openai.ChatMessageRoleSystem, Content: "You are a concise assistant."},
				{Role: openai.ChatMessageRoleUser, Content: body.Message},
			},
		})
		if err != nil {
			// A 401 here usually means the virtual key is wrong; a 404 means the
			// model name is not enabled for this key (check VK_AVAILABLE_LLM_MODELS).
			log.Printf("ai: completion failed: %v", err)
			http.Error(w, "AI request failed", http.StatusBadGateway)
			return
		}

		w.Header().Set("Content-Type", "application/json")
		log.Printf("ai: completion model=%s tokens=%d", resp.Model, resp.Usage.TotalTokens)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"model":        resp.Model,
			"reply":        firstChoice(resp),
			"total_tokens": resp.Usage.TotalTokens, // platform meters spend per key
		})
	}
}

func firstChoice(resp openai.ChatCompletionResponse) string {
	if len(resp.Choices) > 0 {
		return resp.Choices[0].Message.Content
	}
	return ""
}

// ============================================================================
// 3) Postgres, Redis, MinIO — platform components, connected via injected env.
// ============================================================================
//
// When you link components to the service, the platform injects ready-to-use
// settings. You do not manage credentials yourself.
//
//   DATABASE_URL  — Postgres component (SQL / durable records)
//
// Tables, columns, and seed INSERTs are owned by your app. Ship an in-app migration
// runner (e.g. golang-migrate, goose) for initial schema + later ALTERs; run pending
// migrations on startup or in your container entrypoint via DATABASE_URL. Optional
// seed data belongs in the same flow (idempotent INSERT … ON CONFLICT). Do not request
// cluster-external DB access — Postgres is in-cluster only; laptop/VPN/port-forward is
// not a supported migration workflow on VibeHub.
//
//   REDIS_URL     — Redis component (shared sessions across replicas, survive restarts, cache, pub/sub)
//
// Create one redis.Client per process (main scope) and reuse it. The Go client
// owns a connection pool; creating it per request is unnecessary churn.
//
// Redis keys never expire unless you set a TTL — use EXPIRE or SET ... EX on every
// session/cache key. Stale keys accumulate forever without TTL (a common oversight).
//
// Redis logical databases (db 0–15) isolate keyspaces — useful for tenant/session
// separation. Platform REDIS_URL uses db 0. Optional REDIS_DB_NUM (user-set on your
// service deployment env, not platform-injected) selects another db index.
//
//   DRAGONFLY_URL — Dragonfly component (Redis-protocol compatible cache). Same client
//                   library as Redis; distinct env name so Redis and Dragonfly can both
//                   be linked. Prefer db 0 — Dragonfly may not support Redis SELECT/db indexes.

//   MINIO_*       — MinIO component (object / file storage — do NOT use ./uploads)
//
// MinIO env contract (all injected when a minio component is linked):
//   MINIO_ENDPOINT   host only, e.g. minio-primary.my-ns.svc.cluster.local
//   MINIO_PORT       usually 9000
//   MINIO_USE_SSL    "true" or "false" (in-cluster is typically false)
//   MINIO_ACCESS_KEY access key for S3 API
//   MINIO_SECRET_KEY secret key for S3 API
//   MINIO_BUCKET     default bucket name, e.g. evidence-files
//
// For uploads use the S3-compatible API (minio-go, boto3, aws-sdk, etc.) with
// endpoint MINIO_ENDPOINT:MINIO_PORT and the injected keys. Never persist user
// files only on the container disk — pods restart and the data is gone.

func pingPostgres(ctx context.Context) string {
	dsn := os.Getenv("DATABASE_URL")
	if dsn == "" {
		return "not linked" // attach a Postgres component to enable
	}
	conn, err := pgx.Connect(ctx, dsn)
	if err != nil {
		return "error: " + err.Error()
	}
	defer conn.Close(ctx)
	// Smoke write/read — proves the linked DATABASE_URL can mutate + query
	// (not just open a TCP connection). Idempotent single-row table.
	_, err = conn.Exec(ctx, `
		CREATE TABLE IF NOT EXISTS vibehub_smoke (
			id smallint PRIMARY KEY,
			note text NOT NULL,
			touched_at timestamptz NOT NULL
		)`)
	if err != nil {
		return "error: " + err.Error()
	}
	_, err = conn.Exec(ctx, `
		INSERT INTO vibehub_smoke (id, note, touched_at) VALUES (1, 'sample', now())
		ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.note, touched_at = now()`)
	if err != nil {
		return "error: " + err.Error()
	}
	var note string
	if err := conn.QueryRow(ctx, `SELECT note FROM vibehub_smoke WHERE id = 1`).Scan(&note); err != nil {
		return "error: " + err.Error()
	}
	if note != "sample" {
		return "error: unexpected smoke row"
	}
	return "ok (r/w)"
}

// loadRedisClient returns a single long-lived *redis.Client for the process. This is safe
// across a linked Redis/Dragonfly pod restart (which changes that pod's IP, not this hostname):
// go-redis dials lazily and re-resolves the hostname on every new connection it opens, so a
// broken connection after a restart is replaced with a fresh, correctly-resolved one — no
// manual reconnect/DNS-refresh logic needed here.
func loadRedisClient() (*redis.Client, error) {
	raw := os.Getenv("REDIS_URL")
	if raw == "" {
		return nil, nil // attach a Redis component to enable
	}
	opt, err := redis.ParseURL(raw)
	if err != nil {
		return nil, err
	}
	if db := os.Getenv("REDIS_DB_NUM"); db != "" {
		if n, err := strconv.Atoi(db); err == nil {
			opt.DB = n
		}
	}
	return redis.NewClient(opt), nil
}

func loadDragonflyClient() (*redis.Client, error) {
	raw := os.Getenv("DRAGONFLY_URL")
	if raw == "" {
		return nil, nil // attach a Dragonfly component to enable
	}
	opt, err := redis.ParseURL(raw)
	if err != nil {
		return nil, err
	}
	return redis.NewClient(opt), nil
}

func pingRedis(ctx context.Context, client *redis.Client, initErr error) string {
	if initErr != nil {
		return "error: " + initErr.Error()
	}
	if client == nil {
		return "not linked"
	}
	return smokeRedisKV(ctx, client, "vibehub:smoke:redis")
}

func pingDragonfly(ctx context.Context, client *redis.Client, initErr error) string {
	if initErr != nil {
		return "error: " + initErr.Error()
	}
	if client == nil {
		return "not linked"
	}
	// Separate key from Redis so both can be linked and exercised together.
	return smokeRedisKV(ctx, client, "vibehub:smoke:dragonfly")
}

// smokeRedisKV writes a short-TTL key and reads it back — proves REDIS_URL /
// DRAGONFLY_URL is usable beyond PING (sessions/cache path).
func smokeRedisKV(ctx context.Context, client *redis.Client, key string) string {
	val := time.Now().UTC().Format(time.RFC3339Nano)
	if err := client.Set(ctx, key, val, 2*time.Minute).Err(); err != nil {
		return "error: " + err.Error()
	}
	got, err := client.Get(ctx, key).Result()
	if err != nil {
		return "error: " + err.Error()
	}
	if got != val {
		return "error: smoke mismatch"
	}
	return "ok (r/w)"
}

func pingMinIO(ctx context.Context) string {
	host := os.Getenv("MINIO_ENDPOINT")
	if host == "" {
		return "not linked" // attach a MinIO component to enable
	}
	port := os.Getenv("MINIO_PORT")
	if port == "" {
		port = "9000"
	}
	scheme := "http"
	if strings.EqualFold(os.Getenv("MINIO_USE_SSL"), "true") {
		scheme = "https"
	}
	// Liveness path served by the MinIO image — no SDK required for a connectivity check.
	url := fmt.Sprintf("%s://%s:%s/minio/health/live", scheme, host, port)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return "error: " + err.Error()
	}
	resp, err := outboundHTTP.Do(req)
	if err != nil {
		return "error: " + err.Error()
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Sprintf("error: status %d", resp.StatusCode)
	}
	bucket := os.Getenv("MINIO_BUCKET")
	if bucket == "" {
		return "ok"
	}
	// Upload example (add github.com/minio/minio-go/v7 to go.mod):
	//   client, _ := minio.New(host+":"+port, &minio.Options{
	//       Creds:  credentials.NewStaticV4(os.Getenv("MINIO_ACCESS_KEY"), os.Getenv("MINIO_SECRET_KEY"), ""),
	//       Secure: strings.EqualFold(os.Getenv("MINIO_USE_SSL"), "true"),
	//   })
	//   client.PutObject(ctx, bucket, "uploads/"+filename, reader, size, minio.PutObjectOptions{})
	return "ok (bucket=" + bucket + ")"
}

//   SEAWEEDFS_* / RUSTFS_* — SeaweedFS / RustFS object storage (S3 API)
//
// Same six keys as MinIO under a vendor prefix: <P>_ENDPOINT, <P>_PORT, <P>_USE_SSL,
// <P>_ACCESS_KEY, <P>_SECRET_KEY, <P>_BUCKET. Prefixes differ on purpose so several stores
// can be linked to one service. Real apps should use an S3 SDK (aws-sdk-go-v2 with
// o.UsePathStyle = true, region "us-east-1"); this smoke signs requests by hand (AWS SigV4)
// only to keep the sample dependency-free.
//
// Smoke: create the bucket if missing (RustFS does not create it; SeaweedFS does), then
// PUT and GET one small object under vibehub-smoke/. Path-style URLs — in-cluster DNS has
// no per-bucket virtual hosts.

type s3Target struct {
	baseURL, host, accessKey, secretKey string
}

func hmacSHA256(key []byte, data string) []byte {
	m := hmac.New(sha256.New, key)
	m.Write([]byte(data))
	return m.Sum(nil)
}

func sha256Hex(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

func (t s3Target) do(ctx context.Context, method, path string, body []byte) (*http.Response, error) {
	amzDate := time.Now().UTC().Format("20060102T150405Z")
	day := amzDate[:8]
	payloadHash := sha256Hex(body)
	const signedHeaders = "host;x-amz-content-sha256;x-amz-date"
	canonical := strings.Join([]string{method, path, "", "host:" + t.host, "x-amz-content-sha256:" + payloadHash,
		"x-amz-date:" + amzDate, "", signedHeaders, payloadHash}, "\n")
	scope := day + "/us-east-1/s3/aws4_request"
	toSign := strings.Join([]string{"AWS4-HMAC-SHA256", amzDate, scope, sha256Hex([]byte(canonical))}, "\n")
	key := []byte("AWS4" + t.secretKey)
	for _, part := range []string{day, "us-east-1", "s3", "aws4_request"} {
		key = hmacSHA256(key, part)
	}
	signature := hex.EncodeToString(hmacSHA256(key, toSign))
	var reader io.Reader
	if method != http.MethodGet {
		reader = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, t.baseURL+path, reader)
	if err != nil {
		return nil, err
	}
	req.Header.Set("x-amz-content-sha256", payloadHash)
	req.Header.Set("x-amz-date", amzDate)
	req.Header.Set("Authorization", "AWS4-HMAC-SHA256 Credential="+t.accessKey+"/"+scope+
		", SignedHeaders="+signedHeaders+", Signature="+signature)
	return outboundHTTP.Do(req)
}

func smokeS3(ctx context.Context, prefix string) string {
	endpoint := os.Getenv(prefix + "_ENDPOINT")
	if endpoint == "" {
		return "not linked"
	}
	host := endpoint
	if port := os.Getenv(prefix + "_PORT"); port != "" {
		host = endpoint + ":" + port
	}
	scheme := "http"
	if strings.EqualFold(os.Getenv(prefix+"_USE_SSL"), "true") {
		scheme = "https"
	}
	t := s3Target{baseURL: scheme + "://" + host, host: host,
		accessKey: os.Getenv(prefix + "_ACCESS_KEY"), secretKey: os.Getenv(prefix + "_SECRET_KEY")}
	bucket := os.Getenv(prefix + "_BUCKET")

	// CreateBucket is idempotent here: 409 BucketAlreadyOwnedByYou counts as success.
	resp, err := t.do(ctx, http.MethodPut, "/"+bucket, nil)
	if err != nil {
		return "error: " + err.Error()
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusConflict {
		return fmt.Sprintf("error: create bucket status %d", resp.StatusCode)
	}
	key := "/" + bucket + "/vibehub-smoke/" + strings.ToLower(prefix) + ".txt"
	val := time.Now().UTC().Format(time.RFC3339Nano)
	if resp, err = t.do(ctx, http.MethodPut, key, []byte(val)); err != nil {
		return "error: " + err.Error()
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Sprintf("error: put status %d", resp.StatusCode)
	}
	if resp, err = t.do(ctx, http.MethodGet, key, nil); err != nil {
		return "error: " + err.Error()
	}
	defer resp.Body.Close()
	got, err := io.ReadAll(resp.Body)
	if err != nil {
		return "error: " + err.Error()
	}
	if resp.StatusCode != http.StatusOK {
		return fmt.Sprintf("error: get status %d", resp.StatusCode)
	}
	if string(got) != val {
		return "error: smoke mismatch"
	}
	return "ok (r/w)"
}

// ============================================================================
// 4) Mail — platform mail gateway via injected per-service credential.
// ============================================================================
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

func mailStatus() string {
	if os.Getenv("VK_MAIL_TOKEN") == "" {
		return "not linked"
	}
	return "ok"
}

func sendMail(ctx context.Context, to []string, subject, text string) (map[string]any, error) {
	apiURL := os.Getenv("VK_MAIL_API_URL")
	token := os.Getenv("VK_MAIL_TOKEN")
	if apiURL == "" || token == "" {
		return nil, fmt.Errorf("mail disabled — VK_MAIL_TOKEN not set")
	}

	payload, err := json.Marshal(map[string]any{"to": to, "subject": subject, "text": text})
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, apiURL, strings.NewReader(string(payload)))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Content-Type", "application/json")

	resp, err := outboundHTTP.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusAccepted {
		return nil, fmt.Errorf("mail send failed: status %d", resp.StatusCode)
	}
	var body struct {
		Data map[string]any `json:"data"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&body); err != nil {
		return nil, err
	}
	log.Printf("mail: queued queue_id=%v", body.Data["queue_id"])
	return body.Data, nil
}

func mailTestHandler(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var body struct {
		To string `json:"to"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil || strings.TrimSpace(body.To) == "" {
		http.Error(w, "to is required", http.StatusBadRequest)
		return
	}

	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	data, err := sendMail(ctx, []string{body.To}, "VibeHub sample: test mail",
		"This is a test email sent via the platform mail gateway.")
	if err != nil {
		log.Printf("mail: send failed: %v", err)
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{"data": data})
}

// ============================================================================
// main — wire everything together.
// ============================================================================

func main() {
	auth := loadAuth()
	ai := loadAI()
	aiClient := newAIClient(ai)
	redisClient, redisErr := loadRedisClient()
	if redisErr != nil {
		log.Printf("redis: config error: %v", redisErr)
	}
	if redisClient != nil {
		defer redisClient.Close()
	}
	dfClient, dfErr := loadDragonflyClient()
	if dfErr != nil {
		log.Printf("dragonfly: config error: %v", dfErr)
	}
	if dfClient != nil {
		defer dfClient.Close()
	}

	mux := http.NewServeMux()

	// Health/readiness probes MUST be registered BEFORE auth middleware, otherwise
	// Kubernetes probes get redirected to the login page and the pod never goes ready.
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) { fmt.Fprint(w, "ok") })
	mux.HandleFunc("/readyz", func(w http.ResponseWriter, _ *http.Request) { fmt.Fprint(w, "ok") })

	mux.HandleFunc("/login", func(w http.ResponseWriter, r *http.Request) {
		loginRedirect(auth, w, r)
	})
	mux.HandleFunc("/logout", func(w http.ResponseWriter, r *http.Request) {
		if u, ok := currentUser(r); ok {
			log.Printf("sso: logout email=%s", u.Email)
		}
		clearSession(w)
		http.Redirect(w, r, "/", http.StatusFound)
	})

	// "/" — landing (public) or gated dashboard entry (see APP_AUTH_MODE).
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if authMode() == "gate" {
			auth.requireLogin(func(w http.ResponseWriter, r *http.Request) {
				u, _ := currentUser(r)
				writeDashboard(w, r, u, ai, auth, redisClient, redisErr, dfClient, dfErr)
			})(w, r)
			return
		}
		if _, ok := currentUser(r); ok {
			http.Redirect(w, r, "/app", http.StatusFound)
			return
		}
		writeLanding(w, r, auth, redisClient, redisErr, dfClient, dfErr)
	})

	// "/app" — authenticated dashboard (protected in landing mode).
	mux.HandleFunc("/app", auth.requireLogin(func(w http.ResponseWriter, r *http.Request) {
		u, _ := currentUser(r)
		writeDashboard(w, r, u, ai, auth, redisClient, redisErr, dfClient, dfErr)
	}))

	// "/chat" — public AI UI (GET) + API (POST). No SSO — your product may gate this separately.
	mux.HandleFunc("/chat", func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodGet:
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			fmt.Fprint(w, chatPageHTML(ai))
		case http.MethodPost:
			chatHandler(aiClient, ai)(w, r)
		default:
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		}
	})

	mux.HandleFunc("/mail/test", mailTestHandler)

	port := os.Getenv("PORT")
	if port == "" {
		port = "8080"
	}
	log.Printf("listening on :%s (sso_enabled=%t, ai_enabled=%t, mail_enabled=%t)", port, auth.enabled, ai.apiKey != "", mailStatus() == "ok")

	srv := &http.Server{Addr: ":" + port, Handler: mux}
	go func() {
		if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			log.Fatal(err)
		}
	}()

	// The platform sends SIGTERM before killing this pod (rollout, scale-down, restart) with
	// a grace period, then force-kills it. Without this, raw http.ListenAndServe drops
	// in-flight requests the instant the process exits on every deploy.
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGTERM, syscall.SIGINT)
	<-stop
	log.Print("SIGTERM received, draining connections")
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	if err := srv.Shutdown(ctx); err != nil {
		log.Printf("graceful shutdown failed: %v", err)
	}
}

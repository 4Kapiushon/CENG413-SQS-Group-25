# Skillset `java-maven`

**Port:** `8080` · **Entry:** `src/main/java/com/example/Application.java` · **Index:** [../README.md](../README.md)

Copy the Java source tree, root `pom.xml`, and `Dockerfile` before the first platform build.

**Pinned versions:** Maven has no lock file. `pom.xml` names exact versions (no ranges, no `LATEST` / `RELEASE`) and the Spring Boot parent manages the transitive ones, so every build resolves the same set. Change a version only in `pom.xml`, in the same change as the code that needs it.

## Dependencies

Spring Boot Web, PostgreSQL driver, Jedis, `com.openai:openai-java`.

## Local run

```bash
mvn -DskipTests spring-boot:run
```

Default listen port **8080** (Spring Boot). AI Workspace (`workspace-java`) forces
`SERVER_PORT=3000` / `server.address=0.0.0.0`.

## Stack notes

- JDBC needs `jdbc:postgresql://` — platform injects `postgresql://` as `DATABASE_URL`.
- `StackExchange.Redis` N/A — sample uses Jedis with `redis://` URI mapping.
- Register `/healthz` and `/readyz` **before** SSO interceptor (see sample).

## Files

| File | Role |
|------|------|
| `pom.xml` | Spring Boot 3.4 parent + web / postgres / jedis / openai-java |
| `Application.java` | Annotated Spring Boot reference |
| `Dockerfile` | Maven multi-stage, `EXPOSE 8080`, `/healthz` |

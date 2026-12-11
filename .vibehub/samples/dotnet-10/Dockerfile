FROM mcr.microsoft.com/dotnet/sdk:10.0-alpine AS build
WORKDIR /src
COPY *.csproj packages.lock.json ./
RUN dotnet restore --locked-mode
COPY . .
RUN dotnet publish -c Release -o /publish

FROM mcr.microsoft.com/dotnet/aspnet:10.0-alpine AS runtime
WORKDIR /app
ENV DOTNET_RUNNING_IN_CONTAINER=true ASPNETCORE_URLS=http://+:8080
# The .NET Alpine runtime image may already contain an "app" group/user.
# Use unique names to avoid "group 'app' in use" during Kaniko/docker builds.
COPY .vibehub/samples/_shared/alpine-apk-upgrade.sh /tmp/vibehub-alpine-upgrade.sh
RUN sh /tmp/vibehub-alpine-upgrade.sh && rm /tmp/vibehub-alpine-upgrade.sh \
 && addgroup -g 1001 -S appgroup && adduser -S -u 1001 -G appgroup appuser
USER appuser
COPY --from=build --chown=appuser:appgroup /publish .
EXPOSE 8080
HEALTHCHECK --interval=15s CMD wget -qO- http://localhost:8080/healthz || exit 1
ENTRYPOINT ["dotnet","App.dll"]

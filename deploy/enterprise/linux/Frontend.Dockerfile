# Reuse the upstream frontend dependencies, then ship only the rebuilt runtime.
ARG UPSTREAM_FRONTEND_IMAGE=ghcr.io/bytedance/deer-flow-frontend@sha256:61fa2096265e277046f36f64d6e2c5ece91e76b8203463ba4b91ad77ae439fb9
FROM ${UPSTREAM_FRONTEND_IMAGE} AS build
WORKDIR /app/frontend
COPY ["frontend/src/app/(auth)/login/page.tsx", "src/app/(auth)/login/page.tsx"]
COPY frontend/src/components/workspace/input-box.tsx src/components/workspace/input-box.tsx
COPY frontend/src/components/workspace/settings/account-settings-page.tsx src/components/workspace/settings/account-settings-page.tsx
COPY frontend/src/components/workspace/settings/user-settings-page.tsx src/components/workspace/settings/user-settings-page.tsx
COPY frontend/src/core/auth/types.ts src/core/auth/types.ts
COPY frontend/src/core/threads/hooks.ts src/core/threads/hooks.ts
COPY frontend/src/components/workspace/capabilities/enterprise-skill-gallery.tsx src/components/workspace/capabilities/enterprise-skill-gallery.tsx
COPY frontend/src/components/workspace/capabilities/skill-gallery.tsx src/components/workspace/capabilities/skill-gallery.tsx
COPY frontend/src/components/workspace/mentions/mention-picker.tsx src/components/workspace/mentions/mention-picker.tsx
COPY frontend/src/core/skills/api.ts src/core/skills/api.ts
COPY frontend/src/core/skills/hooks.ts src/core/skills/hooks.ts
COPY frontend/src/core/skills/skillhub-api.ts src/core/skills/skillhub-api.ts
COPY frontend/src/core/skills/type.ts src/core/skills/type.ts
COPY frontend/src/core/i18n/locales/types.ts src/core/i18n/locales/types.ts
COPY frontend/src/core/i18n/locales/en-US.ts src/core/i18n/locales/en-US.ts
COPY frontend/src/core/i18n/locales/zh-CN.ts src/core/i18n/locales/zh-CN.ts
RUN sed -i "/^const config = {/a\  experimental: { webpackMemoryOptimizations: true }," next.config.js
RUN --network=none rm -rf .next && \
    SKIP_ENV_VALIDATION=1 NEXT_CONFIG_BUILD_OUTPUT=standalone NEXT_TELEMETRY_DISABLED=1 DEER_FLOW_INTERNAL_GATEWAY_BASE_URL=http://gateway:8001 \
    CIRCLE_NODE_TOTAL=2 RAYON_NUM_THREADS=2 NODE_OPTIONS=--max-old-space-size=3584 \
    node node_modules/next/dist/bin/next build --webpack && \
    node scripts/build-search-index.mjs

FROM public.ecr.aws/docker/library/node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a
WORKDIR /app/frontend
ENV NODE_ENV=production HOSTNAME=0.0.0.0 PORT=3000
COPY --from=build /app/frontend/.next/standalone ./
COPY --from=build /app/frontend/.next/static ./.next/static
COPY --from=build /app/frontend/public ./public
EXPOSE 3000
CMD ["node", "server.js"]

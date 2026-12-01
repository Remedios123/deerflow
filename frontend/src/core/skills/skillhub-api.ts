import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

import { isErrorDetailRecord, readSkillErrorDetail } from "./error-detail";
import type {
  SkillHubCatalogPage,
  SkillHubNamespaceScope,
  SkillHubSelection,
  SkillHubSkill,
  SkillHubStatus,
} from "./type";

export class SkillHubRequestError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
  ) {
    super(code);
    this.name = "SkillHubRequestError";
  }
}

async function requestSkillHub<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(
    `${getBackendBaseURL()}/api/skills/skillhub${path}`,
    {
      ...init,
      cache: "no-store",
    },
  );
  if (!response.ok) {
    const detail = await readSkillErrorDetail(response);
    const code = isErrorDetailRecord(detail) ? detail.code : undefined;
    throw new SkillHubRequestError(
      response.status,
      typeof code === "string" ? code : "unavailable",
    );
  }
  return (await response.json()) as T;
}

export function loadSkillHubStatus(signal: AbortSignal) {
  return requestSkillHub<SkillHubStatus>("/status", { signal });
}

export function loadSkillHubCatalog(
  scope: SkillHubNamespaceScope,
  query: string,
  page: number,
  signal: AbortSignal,
) {
  const search = new URLSearchParams({
    namespaceScope: scope,
    q: query,
    page: String(page),
  });
  return requestSkillHub<SkillHubCatalogPage>(`/catalog?${search}`, { signal });
}

export function setSkillHubSelection(
  skill: Pick<SkillHubSkill, "namespace" | "slug">,
  enabled: boolean,
) {
  const { namespace, slug } = skill;
  return requestSkillHub<SkillHubSelection>(
    `/selection/${encodeURIComponent(namespace)}/${encodeURIComponent(slug)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    },
  );
}

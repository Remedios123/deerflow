"use client";

import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryResult,
} from "@tanstack/react-query";
import { ArrowUpRightIcon, RefreshCwIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
} from "@/components/ui/empty";
import { Switch } from "@/components/ui/switch";
import { useI18n } from "@/core/i18n/hooks";
import {
  loadSkillHubCatalog,
  setSkillHubSelection,
  SkillHubRequestError,
} from "@/core/skills/skillhub-api";
import type {
  SkillHubNamespaceScope,
  SkillHubSkill,
  SkillHubStatus,
} from "@/core/skills/type";

import { isSafeHref } from "../messages/markdown-link";

import { CapabilityCard, CapabilityIcon } from "./capability-card";

export function EnterpriseSkillGallery({
  userId,
  scope,
  query,
  status,
}: {
  userId: string;
  scope: SkillHubNamespaceScope;
  query: string;
  status: UseQueryResult<SkillHubStatus>;
}) {
  const { t } = useI18n();
  const labels = t.capabilities.enterpriseSkills;
  const queryClient = useQueryClient();
  const [pagination, setPagination] = useState({ query, page: 0 });
  const page = pagination.query === query ? pagination.page : 0;
  if (pagination.query !== query) setPagination({ query, page: 0 });
  const catalogKey = ["skillhub-catalog", userId];
  const catalog = useQuery({
    queryKey: [...catalogKey, scope, query, page],
    queryFn: ({ signal }) => loadSkillHubCatalog(scope, query, page, signal),
    enabled: !!status.data?.enabled && !status.error,
    gcTime: 0,
    retry: false,
  });
  const selection = useMutation({
    mutationFn: ({
      skill,
      enabled,
    }: {
      skill: SkillHubSkill;
      enabled: boolean;
    }) => setSkillHubSelection(skill, enabled),
    retry: false,
    onSuccess: async () => {
      await queryClient.cancelQueries({ queryKey: catalogKey });
      await queryClient.invalidateQueries({ queryKey: catalogKey });
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["skills"] });
    },
  });
  const loading = status.isFetching || catalog.isFetching;
  const busy = loading || selection.isPending;
  const error = status.error ?? selection.error ?? catalog.error;
  const code = error instanceof SkillHubRequestError ? error.code : undefined;
  let message: string | undefined;
  switch (code) {
    case "account_required":
      message = labels.accountRequired;
      break;
    case "account_pending":
      message = labels.accountPending;
      break;
    case "account_blocked":
      message = labels.accountBlocked;
      break;
    case "disabled":
      message = labels.disabled;
      break;
    case "skill_unavailable":
      message = labels.skillUnavailable;
      break;
    default:
      if (error) message = labels.unavailable;
      else if (status.data?.enabled === false) message = labels.disabled;
  }

  async function refresh() {
    const result = await status.refetch();
    if (result.data?.enabled && !result.error) {
      await catalog.refetch({ cancelRefetch: false });
    }
    selection.reset();
  }

  const loginUrl = status.data?.login_url;
  const safeLoginUrl =
    loginUrl && /^https?:\/\//i.test(loginUrl) && isSafeHref(loginUrl)
      ? loginUrl
      : null;
  const { items = [], total = 0, size = 0 } = catalog.data ?? {};
  const lastPage = size > 0 ? Math.max(1, Math.ceil(total / size)) : 1;

  const refreshButton = (
    <Button variant="outline" size="sm" onClick={refresh} disabled={busy}>
      <RefreshCwIcon />
      {labels.refresh}
    </Button>
  );

  if (message) {
    return (
      <Empty className="border border-dashed" aria-busy={loading}>
        <EmptyHeader>
          <EmptyDescription role="status">{message}</EmptyDescription>
        </EmptyHeader>
        <EmptyContent className="w-auto flex-row flex-wrap justify-center">
          {code === "account_required" && safeLoginUrl && (
            <Button size="sm" asChild>
              <a href={safeLoginUrl} target="_blank" rel="noopener noreferrer">
                {labels.activate}
                <ArrowUpRightIcon />
              </a>
            </Button>
          )}
          {refreshButton}
        </EmptyContent>
      </Empty>
    );
  }

  return (
    <div className="flex flex-col gap-4" aria-busy={busy}>
      <div className="flex justify-end">{refreshButton}</div>
      {!catalog.data ? (
        <p className="text-muted-foreground text-sm" role="status">
          {t.common.loading}
        </p>
      ) : items.length === 0 ? (
        <Empty>
          <EmptyHeader>
            <EmptyDescription>
              {query
                ? t.capabilities.noResults
                : scope === "PERSONAL"
                  ? labels.personalEmpty
                  : labels.empty}
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {items.map((skill) => {
            const revoked = skill.state === "version_unavailable";
            const enabled = skill.state === "enabled" && skill.enabled;
            return (
              <CapabilityCard
                key={JSON.stringify([skill.namespace, skill.slug])}
                name={skill.name}
                description={skill.description}
                label={
                  scope === "PERSONAL" ? t.capabilities.custom : labels.title
                }
                icon={<CapabilityIcon name={skill.slug} skill />}
                status={
                  <span className="flex flex-col gap-1">
                    <span>
                      {enabled
                        ? t.capabilities.enabled
                        : t.capabilities.disabled}
                    </span>
                    {revoked ? (
                      <span>
                        {labels.versionUnavailable(skill.pinned_version)}
                      </span>
                    ) : (
                      skill.pinned_version && (
                        <span>
                          {labels.pinnedVersion(skill.pinned_version)}
                        </span>
                      )
                    )}
                    {!enabled && skill.version && (
                      <span>{labels.availableVersion(skill.version)}</span>
                    )}
                    {revoked && skill.version && <span>{labels.reenable}</span>}
                  </span>
                }
              >
                <Switch
                  aria-label={`${t.capabilities.skillEnabled} ${skill.name}`}
                  checked={enabled}
                  disabled={busy || (!enabled && !skill.version)}
                  onCheckedChange={(enabled) =>
                    selection.mutate({ skill, enabled })
                  }
                />
              </CapabilityCard>
            );
          })}
        </div>
      )}
      {catalog.data && (page > 0 || lastPage > 1) && (
        <div className="flex flex-wrap items-center justify-end gap-3">
          <span className="text-muted-foreground text-sm">
            {labels.page(page + 1, lastPage)}
          </span>
          <Button
            size="sm"
            variant="outline"
            disabled={busy || page === 0}
            onClick={() => setPagination({ query, page: page - 1 })}
          >
            {labels.previousPage}
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={busy || page + 1 >= lastPage}
            onClick={() => setPagination({ query, page: page + 1 })}
          >
            {labels.nextPage}
          </Button>
        </div>
      )}
    </div>
  );
}

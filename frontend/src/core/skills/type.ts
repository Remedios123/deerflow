export interface Skill {
  name: string;
  display_name?: string | null;
  description: string;
  category: string;
  license: string;
  enabled: boolean;
  editable: boolean;
}

export function isEnterpriseSkill(skill: Skill): boolean {
  return (
    skill.category === "integrations" && skill.name.startsWith("skillhub-")
  );
}

export type SkillHubNamespaceScope = "PERSONAL" | "ENTERPRISE";

export interface SkillHubStatus {
  enabled: boolean;
  login_url: string | null;
  publish_url: string | null;
}

export interface SkillHubSelection {
  enabled: boolean;
  pinned_version: string | null;
}

export interface SkillHubSkill extends SkillHubSelection {
  namespace: string;
  slug: string;
  name: string;
  description: string;
  version: string | null;
  state: "available" | "enabled" | "version_unavailable";
}

export interface SkillHubCatalogPage {
  items: SkillHubSkill[];
  total: number;
  page: number;
  size: number;
}

export interface SkillLoadDiagnostic {
  package: string;
  path: "SKILL.md";
  code: "invalid_frontmatter";
  hint?: "quote_colon_value" | null;
  line?: number | null;
  column?: number | null;
}

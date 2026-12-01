import { expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

test.describe("Skill gallery", () => {
  test("links to SkillHub publishing and switches between scoped catalogs", async ({
    page,
  }) => {
    mockLangGraphAPI(page, {
      skills: [
        {
          name: "local-writer",
          description: "Previously installed locally",
          category: "custom",
          enabled: true,
        },
      ],
    });
    const publishUrl =
      "https://skillhub.example.com/skillhub/dashboard/publish";
    await page.route("**/api/skills/skillhub/status", (route) =>
      route.fulfill({ json: { enabled: true, publish_url: publishUrl } }),
    );
    await page.route("**/api/skills/skillhub/catalog?*", (route) => {
      const scope = new URL(route.request().url()).searchParams.get(
        "namespaceScope",
      );
      const personal = scope === "PERSONAL";
      const skills =
        scope === "PERSONAL" || scope === "ENTERPRISE"
          ? [
              {
                namespace: personal ? "personal-example" : "global",
                slug: personal ? "notes" : "reports",
                name: personal ? "Personal Notes" : "Global Reports",
                description: "SkillHub skill",
                version: "1.0.0",
                enabled: false,
                state: "available",
              },
            ]
          : [];
      return route.fulfill({
        json: { items: skills, total: skills.length, page: 0, size: 20 },
      });
    });

    await page.goto("/workspace/capabilities?tab=skills");
    await expect(
      page.getByRole("link", { name: "Publish skill" }),
    ).toHaveAttribute("href", publishUrl);
    await expect(
      page.getByRole("button", { name: "Create skill" }),
    ).toHaveCount(0);
    await page.getByRole("tab", { name: "Enterprise Skills" }).click();
    await expect(page.getByText("Global Reports")).toBeVisible();
    await expect(page.getByText("Personal Notes")).toBeHidden();
    await page.getByRole("tab", { name: "My skills" }).click();
    await expect(page.getByText("Personal Notes")).toBeVisible();
    await expect(page.getByText("Global Reports")).toBeHidden();
    await expect(page.getByText("local-writer")).toBeHidden();
    await page.getByRole("tab", { name: "All skills" }).click();
    await expect(page.getByText("local-writer")).toBeVisible();
  });
  test("places Enterprise Skills before Community without vertical scrolling", async ({
    page,
  }) => {
    mockLangGraphAPI(page, {});
    await page.route("**/api/skills/skillhub/status", (route) =>
      route.fulfill({ json: { enabled: true } }),
    );
    await page.route("**/api/skills/skillhub/catalog?*", (route) =>
      route.fulfill({ json: { items: [], total: 0, page: 0, size: 20 } }),
    );

    await page.goto("/workspace/capabilities?tab=skills");
    const enterprise = page.getByRole("tab", { name: "Enterprise Skills" });
    await expect(enterprise).toBeVisible();
    const tabs = page.getByRole("tablist").filter({ has: enterprise });
    await expect
      .soft(tabs.getByRole("tab"))
      .toHaveText([
        "Built-in",
        "Enterprise Skills",
        "Community",
        "My skills",
        "All skills",
      ]);

    await enterprise.click();
    await expect
      .poll(() =>
        tabs
          .locator("..")
          .evaluate((element) => element.scrollHeight - element.clientHeight),
      )
      .toBe(0);
  });

  test("checks SkillHub access, pins a selected version, and hides cards after access changes", async ({
    page,
  }) => {
    mockLangGraphAPI(page, {
      skills: [
        {
          name: "skillhub-ops-expenses",
          description: "Prepare an expense report",
          category: "integrations",
          enabled: true,
        },
      ],
    });

    const loginUrl = "https://skillhub.example.com/";
    const error = (code: string) => ({ detail: { code, message: code } });
    let access = "account_required";
    let state = "available";
    let version = "2.3.1";
    let pinnedVersion: string | null = null;

    await page.route("**/api/skills/skillhub/status", (route) =>
      route.fulfill({ json: { enabled: true, login_url: loginUrl } }),
    );
    await page.route("**/api/skills/skillhub/catalog?*", (route) => {
      if (access !== "allowed") {
        return route.fulfill({ status: 403, json: error(access) });
      }
      const { searchParams } = new URL(route.request().url());
      const query = searchParams.get("q") ?? "";
      const items = "expense reports".includes(query.toLowerCase())
        ? [
            {
              namespace: "ops",
              slug: "expenses",
              name: "Expense Reports",
              description: "Prepare an expense report",
              version,
              enabled: state === "enabled",
              pinned_version: pinnedVersion,
              state,
            },
          ]
        : [];
      return route.fulfill({
        json: { items, total: items.length, page: 0, size: 20 },
      });
    });
    await page.route(
      "**/api/skills/skillhub/selection/ops/expenses",
      (route) => {
        expect(route.request().method()).toBe("PUT");
        expect(route.request().postDataJSON()).toEqual({ enabled: true });
        state = "enabled";
        pinnedVersion = version;
        return route.fulfill({
          json: { enabled: true, pinned_version: version },
        });
      },
    );

    await page.goto("/workspace/capabilities?tab=skills");
    await page.getByRole("tab", { name: "All skills" }).click();
    await expect(page.getByText("skillhub-ops-expenses")).toBeHidden();
    await page.getByRole("tab", { name: "Enterprise Skills" }).click();
    const open = page.getByRole("link", { name: "Activate SkillHub" });
    await expect(open).toHaveAttribute("href", loginUrl);
    await expect(open).toHaveAttribute("target", "_blank");
    const refresh = page.getByRole("button", { name: "Refresh" });
    access = "account_pending";
    await refresh.click();
    await expect(
      page.getByText("Your SkillHub account is pending approval."),
    ).toBeVisible();
    access = "allowed";
    await refresh.click();
    const card = page
      .getByRole("article")
      .filter({ hasText: "Expense Reports" });
    await expect(card).toBeVisible();
    const search = page.getByRole("textbox", { name: /search skills/i });
    await search.fill("absent");
    await expect(card).toBeHidden();
    await search.fill("expense");
    await expect(card).toBeVisible();

    const toggle = card.getByRole("switch");
    await toggle.click();
    await expect(toggle).toBeChecked();
    await expect(card.getByText("Pinned version 2.3.1")).toBeVisible();
    state = "version_unavailable";
    version = "2.4.0";
    await refresh.click();
    await expect(toggle).not.toBeChecked();
    await expect(card.getByText(/enable the skill again/i)).toBeVisible();
    await toggle.click();
    await expect(toggle).toBeChecked();
    await expect(card.getByText("Pinned version 2.4.0")).toBeVisible();

    access = "account_blocked";
    await refresh.click();
    await expect(
      page.getByText("Your SkillHub account is blocked."),
    ).toBeVisible();
    await expect(card).toBeHidden();
    access = "unavailable";
    await refresh.click();
    await expect(
      page.getByText("SkillHub is temporarily unavailable."),
    ).toBeVisible();
    await expect(card).toBeHidden();
  });

  test("shows a failure and keeps the toggle state when disabling a skill is rejected", async ({
    page,
  }) => {
    mockLangGraphAPI(page, {
      skills: [
        {
          name: "toggle-skill",
          description: "Test skill",
          category: "public",
          enabled: true,
        },
      ],
    });

    void page.route("**/api/suggestions/config", (route) => {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ enabled: false }),
      });
    });

    void page.route("**/api/skills/toggle-skill", (route) => {
      if (route.request().method() === "PUT") {
        return route.fulfill({
          status: 403,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Skill toggle denied" }),
        });
      }
      return route.fallback();
    });

    await page.goto("/workspace/capabilities?tab=skills");
    const toggle = page.getByRole("switch", { name: /toggle-skill/ });

    await expect(page.getByText("toggle-skill")).toBeVisible();
    await expect(toggle).toBeChecked();
    await toggle.click();

    await expect(page.getByText("Skill toggle denied")).toBeVisible();
    await expect(toggle).toBeChecked();
  });
});

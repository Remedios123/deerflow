import { afterEach, expect, rs, test } from "@rstest/core";
import { cleanup, render, screen } from "@testing-library/react";

import { AccountSettingsPage } from "@/components/workspace/settings/account-settings-page";
import { useAuth } from "@/core/auth/AuthProvider";
import { userSchema } from "@/core/auth/types";
import { zhCN } from "@/core/i18n/locales/zh-CN";

rs.mock("@/core/auth/AuthProvider", () => ({ useAuth: rs.fn() }));
rs.mock("@/core/i18n/hooks", () => ({ useI18n: () => ({ t: zhCN }) }));

afterEach(cleanup);

function renderProfile(email: string, provider?: string, employeeId?: string) {
  const user = userSchema.parse({
    id: "test-user",
    email,
    system_role: provider ? "user" : "admin",
    oauth_provider: provider,
    employee_id: employeeId,
  });
  rs.mocked(useAuth).mockReturnValue({
    user,
    isAuthenticated: true,
    isLoading: false,
    logout: rs.fn().mockResolvedValue(undefined),
    refreshUser: rs.fn().mockResolvedValue(undefined),
    applyUser: rs.fn(),
  });
  render(<AccountSettingsPage />);
}

test("shows the verified employee ID and CAS for an email-less employee", () => {
  renderProfile("sso-example@sso.internal", "mcp-gateway", "00176");
  expect(screen.getByText("工号")).toBeTruthy();
  expect(screen.getByText("00176")).toBeTruthy();
  expect(screen.getByText("CAS")).toBeTruthy();
  expect(screen.queryByText("sso-example@sso.internal")).toBeNull();
  expect(screen.queryByText("修改密码")).toBeNull();
});

test("keeps a real SSO email and hides password controls", () => {
  renderProfile("employee@example.com", "mcp-gateway");
  expect(screen.getByText("邮箱")).toBeTruthy();
  expect(screen.getByText("employee@example.com")).toBeTruthy();
  expect(screen.getByText("CAS")).toBeTruthy();
  expect(screen.queryByText("修改密码")).toBeNull();
});

test("local admin retains the email and the password field", () => {
  renderProfile("admin@example.com");
  expect(screen.getByText("admin@example.com")).toBeTruthy();
  expect(screen.getByPlaceholderText("当前密码")).toBeTruthy();
  expect(screen.queryByText("SSO")).toBeNull();
});

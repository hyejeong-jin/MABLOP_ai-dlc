import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import * as api from "../api";
import { OwnKeySection } from "./OwnKeySection";

const auth = vi.hoisted(() => ({ user: { loginId: "m1", name: "회원", role: "member" } as { loginId: string; name: string; role: string } }));
vi.mock("../auth/AuthContext", () => ({ useAuth: () => ({ user: auth.user }) }));

const KEY = "sk-ant-api03-" + "s".repeat(40);
const ENTRY = {
  provider: "anthropic", label: "Claude (Anthropic)", model: "claude-opus-4-1", keyHint: "sk-ant…ssss",
  keyFingerprint: "abc", createdAt: "2026-12-07T00:00:00.000Z", updatedAt: "2026-12-07T00:00:00.000Z",
  lastUsedAt: null, active: true,
};

afterEach(() => vi.restoreAllMocks());

function wire() {
  const calls: Record<string, unknown>[] = [];
  vi.spyOn(api, "postJson").mockImplementation((async (body: Record<string, unknown>) => {
    calls.push(body);
    if (body.action === "user-key-status") return { providers: [], active: null };
    if (body.action === "user-key-register") return { providers: [ENTRY], active: "anthropic", models: ["claude-sonnet-4-5", "claude-opus-4-1"] };
    if (body.action === "user-key-select") return { providers: [{ ...ENTRY, model: body.model }], active: "anthropic" };
    if (body.action === "user-key-delete") return { providers: [], active: null };
    return {};
  }) as typeof api.postJson);
  return calls;
}

test("connect a Claude key, never show it again, pick a model, and delete it", async () => {
  const calls = wire();
  render(<OwnKeySection />);
  await waitFor(() => expect(calls[0]).toEqual({ action: "user-key-status" }));

  fireEvent.change(screen.getByLabelText("API key"), { target: { value: KEY } });
  fireEvent.click(screen.getByRole("button", { name: "연결하기" }));
  const list = await screen.findByRole("list", { name: "연결한 API key" });
  expect(calls[1]).toEqual({ action: "user-key-register", provider: "anthropic", apiKey: KEY });
  expect(screen.getByLabelText("API key")).toHaveValue("");
  expect(document.body.textContent).not.toContain(KEY);
  expect(within(list).getByText("사용 중")).toBeInTheDocument();

  fireEvent.change(within(list).getByLabelText("모델"), { target: { value: "claude-sonnet-4-5" } });
  await waitFor(() => expect(calls[calls.length - 1]).toEqual({ action: "user-key-select", provider: "anthropic", model: "claude-sonnet-4-5" }));

  fireEvent.click(within(list).getByRole("button", { name: "Claude (Anthropic) key 삭제" }));
  fireEvent.click(screen.getByRole("button", { name: "삭제 확인" }));
  await waitFor(() => expect(calls[calls.length - 1]).toEqual({ action: "user-key-delete", provider: "anthropic" }));
  await waitFor(() => expect(screen.queryByRole("list", { name: "연결한 API key" })).toBeNull());
});

test("admins see nothing and send nothing", () => {
  const calls = wire();
  auth.user = { loginId: "root", name: "관리자", role: "admin" };
  const { container } = render(<OwnKeySection />);
  expect(container).toBeEmptyDOMElement();
  expect(calls).toEqual([]);
  auth.user = { loginId: "m1", name: "회원", role: "member" };
});
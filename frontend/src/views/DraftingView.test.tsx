import { render, screen, fireEvent } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { DraftingView } from "./DraftingView";
import draftingSource from "./DraftingView.tsx?raw"; // raw source for the static SDK check
import * as api from "../api";
import * as images from "../images";

// The view reads the session user through useAuth(); the tests choose the role.
const auth = vi.hoisted(() => ({
  user: null as { loginId: string; name: string; role: "member" | "admin" } | null,
}));
vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({
    user: auth.user,
    notice: null,
    login: async () => {},
    register: async () => "",
    logout: () => {},
    replaceToken: () => {},
  }),
}));

// resizeImage uses canvas (not functional in jsdom) -> stub to a tiny blob.
beforeEach(() => {
  auth.user = { loginId: "member1", name: "멤버", role: "member" };
  vi.spyOn(images, "resizeImage").mockImplementation(
    async (file: Blob) =>
      new Blob([new Uint8Array([1, 2, 3])], {
        type: (file as File).type || "image/jpeg",
      }),
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

// Wire postJson to walk the 3 backend actions in order; capture their payloads.
function wireApi() {
  const calls: Record<string, unknown>[] = [];
  const postJson = vi.spyOn(api, "postJson").mockImplementation(async (body) => {
    // user-key-status (내 API key option) is not a drafting step
    if (body.action === "user-key-status") return { providers: [], active: null } as never;
    calls.push(body);
    switch (body.action) {
      case "issue-presigned-urls": {
        const files = body.files as { filename: string }[];
        return {
          uploads: files.map((_, i) => ({
            key: `images/img${i}.jpg`,
            url: `https://s3.example/put/${i}`,
            method: "PUT",
          })),
        } as never;
      }
      case "analyze-images":
        return { captions: [] } as never;
      case "generate-draft":
        return {
          draftId: "draft-1",
          markdown: "# 제목\n\n본문 ![img-1]",
        } as never;
      default:
        return {} as never;
    }
  });
  return { calls, postJson };
}

function makeFile(name: string): File {
  return new File([new Uint8Array([9, 9, 9])], name, { type: "image/jpeg" });
}

function attach(files: File[]) {
  const input = screen.getByLabelText("이미지 첨부") as HTMLInputElement;
  fireEvent.change(input, { target: { files } });
}

// 10-image cap enforced in the UI (Req 7.4).
test("caps attached images at MAX_IMAGES", () => {
  render(<DraftingView />);
  const twelve = Array.from({ length: 12 }, (_, i) => makeFile(`p${i}.jpg`));
  attach(twelve);
  // one description field rendered per retained image
  expect(screen.getAllByLabelText(/이미지 설명/)).toHaveLength(images.MAX_IMAGES);
});

// Full upload flow: presign -> S3 PUT (raw fetch) -> analyze -> generate; keys only.
test("uploads via presigned PUT and sends only keys to the backend", async () => {
  const { calls } = wireApi();
  const setItem = vi.spyOn(Storage.prototype, "setItem");
  // global fetch stands in for the direct-to-S3 PUT.
  const fetchMock = vi
    .spyOn(globalThis, "fetch")
    .mockResolvedValue(new Response(null, { status: 200 }));

  const onDraftCreated = vi.fn();
  render(<DraftingView onDraftCreated={onDraftCreated} />);
  fireEvent.change(screen.getByLabelText("제목"), { target: { value: "제목" } });
  attach([makeFile("a.jpg"), makeFile("b.jpg")]);
  fireEvent.change(screen.getByLabelText("이미지 설명 1"), {
    target: { value: "사용자 설명" },
  });

  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));

  // generate-draft eventually produces rendered markdown.
  expect(await screen.findByLabelText("초안 결과")).toHaveTextContent("본문");

  // S3 PUT went via raw fetch (not api.ts), with blob bodies.
  expect(fetchMock).toHaveBeenCalledTimes(2);
  for (const call of fetchMock.mock.calls) {
    const init = call[1] as RequestInit;
    expect(init.method).toBe("PUT");
    expect(init.body).toBeInstanceOf(Blob);
  }

  // the new draftId is handed to the parent once
  expect(onDraftCreated).toHaveBeenCalledTimes(1);
  expect(onDraftCreated).toHaveBeenCalledWith("draft-1");
  // nothing is written to localStorage (no token, no last draft)
  expect(setItem).not.toHaveBeenCalled();
  expect(localStorage.length).toBe(0);

  // backend saw all three actions, in order.
  const actions = calls.map((c) => c.action);
  expect(actions).toEqual([
    "issue-presigned-urls",
    "analyze-images",
    "generate-draft",
  ]);

  // analyze-images carries keys (+ optional desc) only -- no File/Blob/binary.
  const analyze = calls.find((c) => c.action === "analyze-images")!;
  const analyzeImages = analyze.images as Record<string, unknown>[];
  expect(analyzeImages).toEqual([
    { key: "images/img0.jpg" },
    { key: "images/img1.jpg", description: "사용자 설명" },
  ]);

  // No request carries a grantId: approved members need no Grant.
  for (const c of calls) expect(c).not.toHaveProperty("grantId");

  // generate-draft carries imageKeys only; nothing in the payload is a File/Blob.
  const gen = calls.find((c) => c.action === "generate-draft")!;
  expect(gen.imageKeys).toEqual(["images/img0.jpg", "images/img1.jpg"]);
  for (const c of calls) {
    for (const v of Object.values(c)) {
      expect(v).not.toBeInstanceOf(Blob);
      expect(v).not.toBeInstanceOf(File);
    }
  }
});

// generate-draft works with no images; renders returned markdown (synchronous UX).
test("generates a draft with no images and renders markdown", async () => {
  const { calls } = wireApi();
  render(<DraftingView />);
  fireEvent.change(screen.getByLabelText("제목"), { target: { value: "x" } });
  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));

  expect(await screen.findByLabelText("초안 결과")).toHaveTextContent("본문");
  const actions = calls.map((c) => c.action);
  expect(actions).toEqual(["generate-draft"]);
  expect((calls[0].imageKeys as string[])).toEqual([]);
});

// Design Principle 1 / Req 6.1: the view must never import a Bedrock/AWS SDK.
test("imports no Bedrock/AWS SDK", () => {
  // only inspect import lines (comments may mention Bedrock/AWS SDK by name).
  const importLines = draftingSource
    .split("\n")
    .filter((line: string) => /^\s*import\b/.test(line))
    .join("\n");
  expect(importLines).not.toMatch(/@aws-sdk|aws-sdk|bedrock/i);
});

// the token field is gone; calls take the body only (api.ts attaches the session token)
test("renders no grant select or token field; postJson gets no token argument", async () => {
  const { postJson } = wireApi();
  render(<DraftingView />);
  expect(screen.queryByLabelText("토큰")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("AI 서비스 토큰 사용 권한")).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("제목"), { target: { value: "x" } });
  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));
  await screen.findByLabelText("초안 결과");
  for (const call of postJson.mock.calls) expect(call).toHaveLength(1);
});

// Task 6.2: approved members need no Grant, so the button is enabled at once and nothing is requested.
test("member: 초안 생성 is enabled immediately with no grant or usage request", () => {
  const { calls } = wireApi();
  render(<DraftingView />);
  expect(screen.getByRole("button", { name: "초안 생성" })).toBeEnabled();
  expect(screen.queryByText(/저품질 초안으로 작성돼요/)).not.toBeInTheDocument();
  expect(screen.queryByLabelText("AI 서비스 토큰 사용 권한")).not.toBeInTheDocument();
  expect(calls).toHaveLength(0);
});

test("member: generate-draft carries no grantId and no lite notice appears", async () => {
  const { calls, postJson } = wireApi();
  render(<DraftingView />);
  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));
  await screen.findByLabelText("초안 결과");
  expect(calls.find((c) => c.action === "generate-draft")).not.toHaveProperty("grantId");
  expect(postJson.mock.calls.map((c) => c[0].action)).not.toContain("grant-list-mine");
  expect(postJson.mock.calls.map((c) => c[0].action)).not.toContain("get-usage");
  expect(screen.queryByText(/저품질 초안으로 작성돼요/)).not.toBeInTheDocument();
});
// 작업 15.3: a quality result carries the 고품질 초안 text badge.
test("a quality draft shows the 고품질 초안 badge", async () => {
  const { postJson } = wireApi();
  const base = postJson.getMockImplementation()!;
  postJson.mockImplementation((async (body: Record<string, unknown>) =>
    body.action === "generate-draft"
      ? { draftId: "d-q", markdown: "# 제목\n\n본문", tier: "quality" }
      : base(body as never)) as never);
  render(<DraftingView />);
  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));

  expect(await screen.findByLabelText("초안 결과")).toBeInTheDocument();
  expect(screen.getByText("고품질 초안")).toBeInTheDocument();
  expect(screen.queryByText("저품질 초안")).not.toBeInTheDocument();
});

// an admin has no grant select either and sends no grantId
test("admin: no grant select, button enabled, generate-draft has no grantId", async () => {
  auth.user = { loginId: "boss", name: "관리자", role: "admin" };
  const { calls } = wireApi();
  render(<DraftingView />);
  expect(screen.queryByLabelText("AI 서비스 토큰 사용 권한")).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("제목"), { target: { value: "x" } });
  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));
  await screen.findByLabelText("초안 결과");
  expect(calls).toHaveLength(1);
  expect(calls[0]).not.toHaveProperty("grantId");
});

// a 403 shows the backend message and requests no grant list
test("403 forbidden shows the backend message without any grant request", async () => {
  const actionsSeen: string[] = [];
  vi.spyOn(api, "postJson").mockImplementation((async (body: Record<string, unknown>) => {
    actionsSeen.push(String(body.action));
    throw new api.ApiRequestError(403, "forbidden", "계정이 승인되지 않았습니다.");
  }) as never);
  render(<DraftingView />);
  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("forbidden: 계정이 승인되지 않았습니다.");
  expect(actionsSeen).not.toContain("grant-list-mine");
});
test("shows the general-style notice when nothing has been learned yet", async () => {
  const { postJson } = wireApi();
  const base = postJson.getMockImplementation()!;
  postJson.mockImplementation((async (body: Record<string, unknown>) =>
    body.action === "generate-draft"
      ? { draftId: "draft-2", markdown: "# 제목\n\n본문", generalStyle: true }
      : base(body as never)) as never);

  render(<DraftingView />);
  fireEvent.change(screen.getByLabelText("제목"), { target: { value: "제목" } });
  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));

  expect(await screen.findByLabelText("초안 결과")).toBeInTheDocument();
  expect(screen.getByText(/일반 문체로 작성되었습니다/)).toBeInTheDocument();
});

const RUNS = [
  { runId: "run-1", status: "completed", requestedAt: "2025-01-01T00:00:00.000Z", keyword: "제주 여행" },
  { runId: "run-0", status: "completed", requestedAt: "2024-12-01T00:00:00.000Z" },
];

function wireRuns() {
  const wired = wireApi();
  const base = wired.postJson.getMockImplementation()!;
  wired.postJson.mockImplementation((async (body: Record<string, unknown>) => {
    if (body.action === "list-research-runs") return { runs: RUNS } as never;
    return base(body as never);
  }) as never);
  return wired;
}

async function generate() {
  fireEvent.click(screen.getByRole("button", { name: "초안 생성" }));
  await screen.findByLabelText("초안 결과");
}

test("sends no researchRunIds when nothing is selected, never vocIds", async () => {
  const { calls } = wireRuns();
  render(<DraftingView />);
  fireEvent.click(screen.getByRole("button", { name: "글 재료 선택하기" }));
  expect(await screen.findByRole("button", { name: "글 재료 추가: 2025-01-01 09:00 · 제주 여행" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "글 재료 추가: 2024-12-01 09:00 · 키워드 없음(이전 형식)" })).toBeInTheDocument();
  expect(calls.some((c) => c.action === "list-voc")).toBe(false);
  await generate();
  const plain = calls.find((c) => c.action === "generate-draft")!;
  expect(plain).not.toHaveProperty("researchRunIds");
  expect(plain).not.toHaveProperty("researchRunId");
  expect(plain).not.toHaveProperty("vocIds");
});

test("+/− builds an ordered, deduped researchRunIds list", async () => {
  const { calls } = wireRuns();
  render(<DraftingView />);
  fireEvent.click(screen.getByRole("button", { name: "글 재료 선택하기" }));
  const addOld = await screen.findByRole("button", { name: /글 재료 추가: 2024-12-01/ });
  const addNew = screen.getByRole("button", { name: /글 재료 추가: 2025-01-01/ });
  fireEvent.click(addOld);
  fireEvent.click(addNew);
  fireEvent.click(addOld); // already selected: disabled, no duplicate
  expect(addOld).toBeDisabled();
  const picked = screen.getByRole("group", { name: "선택한 글 재료" });
  expect(picked.querySelectorAll("li")).toHaveLength(2);
  await generate();
  expect(calls.find((c) => c.action === "generate-draft")).toHaveProperty("researchRunIds", ["run-0", "run-1"]);

  calls.length = 0;
  fireEvent.click(screen.getByRole("button", { name: /글 재료 빼기: 2024-12-01/ }));
  await generate();
  expect(calls.find((c) => c.action === "generate-draft")).toHaveProperty("researchRunIds", ["run-1"]);
});

test("initialResearchRunId is added to the selection and sent as researchRunIds", async () => {
  const { calls } = wireApi();
  render(<DraftingView initialResearchRunId="run-9" />);
  await generate();
  const sent = calls.find((c) => c.action === "generate-draft")!;
  expect(sent).toHaveProperty("researchRunIds", ["run-9"]);
  expect(sent).not.toHaveProperty("researchRunId");
});

test("controlled selection reports additions to the owner", async () => {
  wireRuns();
  const onChange = vi.fn();
  render(<DraftingView researchRunIds={["run-9"]} onResearchRunIdsChange={onChange} />);
  fireEvent.click(await screen.findByRole("button", { name: /글 재료 추가: 2025-01-01/ }));
  expect(onChange).toHaveBeenLastCalledWith(["run-9", "run-1"]);
});

test("initialResearchRunId loads a read-only preview of the last selected run", async () => {
  const { postJson } = wireApi();
  const base = postJson.getMockImplementation()!;
  const details: Record<string, unknown> = {
    "run-9": {
      run: { runId: "run-9", status: "completed", requestedAt: "2025-02-03T01:30:00.000Z", keyword: "서울 맛집" },
      summary: { overview: "서울 맛집 개요", sections: [{ heading: "추천 거리", points: [{ text: "성수동 카페거리", sourceIds: [] }] }] },
    },
    "run-1": {
      run: { runId: "run-1", status: "completed", requestedAt: "2025-01-01T00:00:00.000Z", keyword: "제주 여행" },
      summary: { overview: "제주 개요", sections: [] },
    },
  };
  postJson.mockImplementation((async (body: Record<string, unknown>) => {
    if (body.action === "list-research-runs") return { runs: [RUNS[0]] } as never;
    if (body.action === "get-research-run") return details[body.runId as string] as never;
    return base(body as never);
  }) as never);
  render(<DraftingView initialResearchRunId="run-9" />);
  expect(await screen.findByText("서울 맛집 개요")).toBeInTheDocument();
  expect(screen.getByText("성수동 카페거리")).toBeInTheDocument();
  expect(await screen.findByText("2025-02-03 10:30 · 서울 맛집")).toBeInTheDocument();
  fireEvent.click(await screen.findByRole("button", { name: /글 재료 추가: 2025-01-01/ }));
  expect(await screen.findByText("제주 개요")).toBeInTheDocument();
  expect(screen.queryByText("서울 맛집 개요")).not.toBeInTheDocument();
});

test("has no pasted-material input and never sends materialText", async () => {
  const { calls } = wireApi();
  render(<DraftingView />);
  expect(screen.queryByLabelText(/붙여넣을 재료/)).not.toBeInTheDocument();
  await generate();
  expect(calls.find((c) => c.action === "generate-draft")).not.toHaveProperty("materialText");
  expect(draftingSource).not.toContain("materialText");
});

test("shows how many selected runs the server excluded", async () => {
  const { postJson } = wireApi();
  const base = postJson.getMockImplementation()!;
  postJson.mockImplementation((async (body: Record<string, unknown>) =>
    body.action === "generate-draft"
      ? { draftId: "d", markdown: "# t", excludedResearchRuns: [{ runId: "run-9", reason: "not_found", retryable: false }] }
      : base(body as never)) as never);
  render(<DraftingView initialResearchRunId="run-9" />);
  await generate();
  expect(screen.getByText(/사용하지 못한 글 재료 1건/)).toBeInTheDocument();
  expect(screen.queryByText(/글 재료 출처/)).not.toBeInTheDocument();
});

test("addResearchRunId (used by App for onUseInDraft) appends in order, dedupes and caps", async () => {
  const { addResearchRunId, MAX_RESEARCH_RUNS } = await import("./DraftingView");
  expect(addResearchRunId(["a"], "b")).toEqual(["a", "b"]);
  const same = ["a", "b"];
  expect(addResearchRunId(same, "a")).toBe(same);
  const full = Array.from({ length: MAX_RESEARCH_RUNS }, (_, i) => `r${i}`);
  expect(addResearchRunId(full, "x")).toBe(full);
});

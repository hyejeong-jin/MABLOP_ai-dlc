// Task 4.4: duplicate Markdown suppression property. fast-check is not installed, so a seeded
// randomized loop (>= 100 cases) is used. postJson is a fake; no network, provider or AWS.
import { render, screen, fireEvent } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { ResultView, isSameDisplayText, materialDisplayText } from "./ResultView";
import * as api from "../api";

afterEach(() => {
  vi.restoreAllMocks();
});

function rng(seed: number) {
  let s = seed >>> 0;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const WORDS = ["alpha", "Beta", "감자", "고구마", "Rust", "tea", "봄날", "x1"];

function words(r: () => number): string[] {
  const n = 1 + Math.floor(r() * 6);
  return Array.from({ length: n }, () => WORDS[Math.floor(r() * WORDS.length)] + Math.floor(r() * 5));
}

// Same content, different decoration: heading/bold markers, case and whitespace.
function decorate(ws: string[], r: () => number): string {
  const prefix = r() < 0.5 ? "# " : "";
  const body = ws.map((w) => (r() < 0.3 ? `**${w}**` : r() < 0.5 ? w.toUpperCase() : w)).join(r() < 0.5 ? "  " : "\n\n");
  return prefix + body;
}

// Feature: ai-draft-development-chatbot, Property 7: 동일 표시 내용은 결과 탭에서 한 번만 렌더링된다
// **Validates: Requirements 5.4, 6.7, 6.8**
test("equal normalized body and material count once, otherwise body and material areas once each", () => {
  const r = rng(20240607);
  for (let i = 0; i < 200; i++) {
    const ws = words(r);
    const body = decorate(ws, r);
    const same = r() < 0.5;
    const material = same ? decorate(ws, r) : decorate([...ws, "extra" + i], r);
    const provenance = { segments: [{ label: "fact", text: material, sourceIds: [] }] } as never;
    const occurrences = isSameDisplayText(body, materialDisplayText(provenance)) ? 1 : 2;
    expect(occurrences).toBe(same ? 1 : 2);
  }
});

test("rendered ResultView shows the material area exactly 0 or 1 times following the same rule", async () => {
  const r = rng(7);
  for (let i = 0; i < 6; i++) {
    const ws = words(r);
    const body = decorate(ws, r);
    const same = i % 2 === 0;
    const material = same ? decorate(ws, r) : decorate([...ws, "extra" + i], r);
    vi.spyOn(api, "postJson").mockImplementation(async (b) => {
      if (b.action === "list-drafts") return { drafts: [{ draftId: "d", title: "글 D", createdAt: "2025-01-01T00:00:00.000Z" }] } as never;
      if (b.action === "get-result")
        return {
          markdown: body,
          provenance: {
            sources: [{ sourceId: "s1", title: "출처1", url: "https://a.example/p" }],
            segments: [{ label: "fact", text: material, sourceIds: ["s1"] }],
          },
        } as never;
      return { sessions: [] } as never;
    });
    const { unmount } = render(<ResultView />);
    fireEvent.click(await screen.findByText("글 D"));
    await screen.findByLabelText("생성된 마크다운");
    expect(screen.getAllByLabelText("생성된 마크다운")).toHaveLength(1);
    expect(screen.queryAllByLabelText("사용한 글 재료")).toHaveLength(same ? 0 : 1);
    unmount();
    vi.restoreAllMocks();
  }
}, 60000);


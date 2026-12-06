// Adds jest-dom matchers (toBeInTheDocument, etc.) to Vitest.
import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";

// The sync-fallback typing effect in DraftingView takes ~20 ticks x 20ms of real time before the
// final result element ("초안 결과") appears. Testing Library's 1000ms default findBy timeout is
// too tight when the full suite runs in parallel on a slow machine, so give async queries headroom.
configure({ asyncUtilTimeout: 4000 });

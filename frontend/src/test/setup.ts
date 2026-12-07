import "@testing-library/jest-dom/vitest";
import { vi } from "vitest";

// ResizeObserver polyfill for chart container rendering in jsdom
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
vi.stubGlobal("ResizeObserver", ResizeObserverStub);

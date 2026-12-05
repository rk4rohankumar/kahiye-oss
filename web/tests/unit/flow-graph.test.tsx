// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import FlowGraph from "@/components/flow/FlowGraph";

vi.mock("@xyflow/react/dist/style.css", () => ({}));
vi.mock("@xyflow/react", () => ({
  MarkerType: { ArrowClosed: "arrowclosed" },
  Background: () => null,
  ReactFlow: (props: Record<string, unknown>) => (
    <div data-testid="rf" data-nf={String(props.nodesFocusable)} data-ef={String(props.edgesFocusable)} data-sel={String(props.elementsSelectable)} />
  ),
}));
afterEach(cleanup);

it("graph wrapper is inert and aria-hidden, with nothing focusable", () => {
  const { container, getByTestId } = render(<FlowGraph flow={{ initial: "a", nodes: { a: { instructions: "x" } } }} />);
  const wrapper = container.firstElementChild!;
  expect(wrapper.hasAttribute("inert")).toBe(true);
  expect(wrapper.getAttribute("aria-hidden")).toBe("true");
  expect(wrapper.querySelectorAll("button, a, [tabindex]:not([tabindex='-1'])")).toHaveLength(0);
  expect(getByTestId("rf").dataset).toMatchObject({ nf: "false", ef: "false", sel: "false" });
});

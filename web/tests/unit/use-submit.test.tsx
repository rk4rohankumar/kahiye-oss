// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { useSubmit } from "@/components/auth/useSubmit";

afterEach(cleanup);

function Probe() {
  const { failure, pending, form, onSubmit } = useSubmit(async () => {
    throw new TypeError("network");
  });
  return (
    <form ref={form} onSubmit={onSubmit}>
      <button type="submit" disabled={pending}>go</button>
      <p>{failure?.form}</p>
    </form>
  );
}

describe("useSubmit", () => {
  it("reports a network failure and re-enables the form", async () => {
    render(<Probe />);
    await userEvent.setup().click(screen.getByRole("button"));
    expect(await screen.findByText("Could not reach the server. Try again.")).toBeTruthy();
    expect((screen.getByRole("button") as HTMLButtonElement).disabled).toBe(false);
  });
});

import { describe, expect, it } from "vitest";
import { formErrors, messageOf } from "@/lib/api/errors";

describe("formErrors", () => {
  it("maps loc ['body','config','flow','nodes','greet','exits',0,'to'] to 'flow.nodes.greet.exits.0.to'", () => {
    const body = {
      code: "validation_failed",
      message: "the request is invalid",
      errors: [
        { loc: ["body", "config", "flow", "nodes", "greet", "exits", 0, "to"], msg: "unknown node", type: "value_error" },
        { loc: ["body", "email"], msg: "bad email", type: "value_error" },
        { loc: ["body", "email"], msg: "second message is ignored", type: "value_error" },
      ],
    };
    expect(formErrors(body)).toEqual({
      "flow.nodes.greet.exits.0.to": "unknown node",
      email: "bad email",
    });
  });

  it("returns nothing when the body carries no errors", () => {
    expect(formErrors({ code: "not_found", message: "no such agent" })).toEqual({});
  });
});

describe("messageOf", () => {
  it("prefers the server message and falls back for unknown shapes", () => {
    expect(messageOf({ code: "x", message: "invalid email or password" })).toBe("invalid email or password");
    expect(messageOf(undefined)).toBe("something went wrong");
    expect(messageOf({ detail: "nope" })).toBe("something went wrong");
  });
});

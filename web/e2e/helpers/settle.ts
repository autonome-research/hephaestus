// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
//
// Waiting on conditions rather than on the clock. A fixed sleep is either too
// short on a loaded CI runner (flaky) or longer than it needs to be everywhere
// else (slow); these helpers wait for the thing the sleep was standing in for.
import { expect } from "@playwright/test";

/** `value` as a regular-expression literal, for substring checks in web-first assertions. */
export function literal(value: string): RegExp {
  return new RegExp(value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
}

/**
 * Sample `read` until two consecutive samples are identical, and return the
 * settled value. For state that keeps moving for a while after an input (a
 * damped camera, a render loop catching up) and has no "done" signal of its
 * own: comparing exact samples keeps the later equality checks exact, where a
 * tolerance would hide a real change as readily as the motion's tail.
 */
export async function untilStable<T>(
  read: () => Promise<T>,
  message: string,
  timeout = 10_000,
): Promise<T> {
  let previous: string | undefined;
  let value: T | undefined;
  await expect
    .poll(
      async () => {
        value = await read();
        const current = JSON.stringify(value);
        const same = current === previous;
        previous = current;
        return same;
      },
      { message, timeout, intervals: [50] },
    )
    .toBe(true);
  return value as T;
}

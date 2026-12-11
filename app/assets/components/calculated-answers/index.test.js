// @vitest-environment jsdom

import calculatedAnswers from "./index.js";

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

it("updates read-only answers using only the latest numeric inputs", async () => {
    vi.useFakeTimers();
    document.body.innerHTML = `
        <form action="/questions/total">
            <input name="csrf_token" value="token">
            <input name="source" data-calculation-source>
            <input name="total" data-calculation-result readonly>
            <input name="unrelated" value="not sent">
            <div role="status" data-calculation-status></div>
        </form>`;
    const form = document.querySelector("form");
    const source = form.elements.namedItem("source");
    const total = form.elements.namedItem("total");
    const pending = [];
    const fetch = vi.fn(
        () =>
            new Promise((resolve) => {
                pending.push((value) =>
                    resolve({ ok: true, json: async () => ({ total: value }) }),
                );
            }),
    );
    vi.stubGlobal("fetch", fetch);
    calculatedAnswers(form);

    const changeSource = async (value) => {
        source.value = value;
        source.dispatchEvent(new Event("input", { bubbles: true }));
        await vi.advanceTimersByTimeAsync(250);
    };

    await changeSource("3");
    await changeSource("4");
    expect(fetch.mock.calls[0][1].signal.aborted).toBe(true);
    expect(Object.fromEntries(fetch.mock.calls[1][1].body)).toEqual({
        _calculate: "1",
        csrf_token: "token",
        source: "4",
    });

    pending[1]("8");
    await vi.advanceTimersByTimeAsync(0);
    pending[0]("6");
    await vi.advanceTimersByTimeAsync(0);
    expect(total.value).toBe("8");

    await changeSource("");
    pending[2](null);
    await vi.advanceTimersByTimeAsync(0);
    expect(total.value).toBe("");
});

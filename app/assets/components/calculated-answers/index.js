export default function calculatedAnswers(form) {
    const sources = [...form.querySelectorAll("[data-calculation-source]")];
    const results = [...form.querySelectorAll("[data-calculation-result]")];
    const status = form.querySelector("[data-calculation-status]");
    let timer;
    let request;

    form.addEventListener("input", (event) => {
        if (!sources.includes(event.target)) return;
        clearTimeout(timer);
        request?.abort();
        const controller = new AbortController();
        request = controller;
        timer = setTimeout(async () => {
            const body = new URLSearchParams({ _calculate: "1" });
            const csrf = form.elements.namedItem("csrf_token");
            if (csrf) body.set(csrf.name, csrf.value);
            for (const source of sources) body.set(source.name, source.value);

            try {
                const response = await fetch(form.action, {
                    method: "POST",
                    body,
                    signal: controller.signal,
                });
                if (!response.ok) throw new Error("Calculation unavailable");
                const answers = await response.json();
                if (controller.signal.aborted) return;
                let changed = false;
                for (const result of results) {
                    const value = answers[result.name] ?? "";
                    changed ||= result.value !== value;
                    result.value = value;
                }
                if (changed) status.textContent = "Calculated answers updated.";
            } catch {
                if (controller.signal.aborted) return;
                for (const result of results) result.value = "";
                status.textContent =
                    "Calculated answers will be updated when you continue.";
            }
        }, 250);
    });
}

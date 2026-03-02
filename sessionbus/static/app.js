(function () {
  const REFRESH_INTERVAL_MS = 10000;
  let pendingSnapshotInitialized = false;
  let knownPendingRequestIds = new Set();

  function desktopNotificationsSupported() {
    return typeof window.Notification !== "undefined";
  }

  function getNotificationStateElement() {
    const state = document.querySelector("[data-notification-state]");
    return state instanceof HTMLElement ? state : null;
  }

  function setNotificationState(message, isError) {
    const state = getNotificationStateElement();
    if (!(state instanceof HTMLElement)) {
      return;
    }
    state.classList.toggle("error", Boolean(isError));
    state.textContent = message;
  }

  function syncNotificationControls() {
    const enableButton = document.querySelector("[data-enable-notifications]");
    const state = document.querySelector("[data-notification-state]");
    if (!(enableButton instanceof HTMLButtonElement) || !(state instanceof HTMLElement)) {
      return;
    }

    if (!desktopNotificationsSupported()) {
      enableButton.hidden = true;
      state.classList.add("error");
      state.textContent = "Web notifications unavailable. Native desktop alerts will be used when available.";
      return;
    }

    state.classList.remove("error");
    if (Notification.permission === "granted") {
      enableButton.hidden = true;
      state.textContent = "Desktop notifications are enabled.";
      return;
    }

    if (Notification.permission === "denied") {
      enableButton.hidden = true;
      state.classList.add("error");
      state.textContent = "Browser notifications are blocked. Native desktop alerts will be used when available.";
      return;
    }

    enableButton.hidden = false;
    state.textContent = "Enable notifications for newly pending requests.";
  }

  async function requestNotificationPermission() {
    if (!desktopNotificationsSupported()) {
      return;
    }

    try {
      await Notification.requestPermission();
    } catch (_err) {
      // Keep UI state unchanged if permission flow fails.
    }
    syncNotificationControls();
  }

  async function openNotificationSettings() {
    setNotificationState("Opening notification settings...", false);
    try {
      const response = await fetch("/api/system/open-notification-settings", {
        method: "POST",
        cache: "no-store",
      });
      if (!response.ok) {
        throw new Error(`Open settings failed (${response.status})`);
      }
      const payload = await response.json();
      if (payload.opened) {
        setNotificationState(
          "Notification settings opened. Enable alerts for Terminal/iTerm/Python, then click Send Test Alert.",
          false
        );
        return;
      }
      if (payload.detail === "unsupported_os") {
        setNotificationState("Automatic settings launch is available on macOS only.", true);
        return;
      }
      setNotificationState("Could not open notification settings automatically.", true);
    } catch (_err) {
      setNotificationState("Could not open notification settings automatically.", true);
    }
  }

  async function sendTestNotification() {
    setNotificationState("Sending native desktop test alert...", false);
    try {
      const response = await fetch("/api/system/test-notification", {
        method: "POST",
        cache: "no-store",
      });
      if (!response.ok) {
        throw new Error(`Test notification failed (${response.status})`);
      }

      const payload = await response.json();
      if (payload.sent) {
        setNotificationState("Test alert sent. If nothing appeared, allow notifications in macOS settings.", false);
        return;
      }
      if (payload.detail === "disabled") {
        setNotificationState(
          "Desktop notifications are disabled by AGENTFLOW_DESKTOP_NOTIFICATIONS.",
          true
        );
        return;
      }
      setNotificationState(
        "Test alert could not be delivered. Enable notifications for Terminal/iTerm/Python and retry.",
        true
      );
    } catch (_err) {
      setNotificationState("Test alert failed to send. Please retry.", true);
    }
  }

  function collectPendingRequests() {
    const requests = new Map();
    const items = document.querySelectorAll(".request-item[data-request-id]");
    for (const item of items) {
      const requestId = item.getAttribute("data-request-id");
      if (!requestId) {
        continue;
      }

      const title = item.querySelector(".title")?.textContent?.trim() || "Input Request";
      const priority = item.querySelector(".priority")?.textContent?.trim() || "NORMAL";
      const sessionId = item.querySelector("code")?.textContent?.trim() || "";
      const question = item.querySelector(".question")?.textContent?.trim() || "";
      requests.set(requestId, { requestId, title, priority, sessionId, question });
    }
    return requests;
  }

  function formatNotificationBody(requestInfo) {
    const lines = [];
    lines.push(`Priority: ${requestInfo.priority}`);
    if (requestInfo.sessionId) {
      lines.push(`Session: ${requestInfo.sessionId}`);
    }
    if (requestInfo.question) {
      const normalized = requestInfo.question.replace(/\s+/g, " ").trim();
      lines.push(normalized.length > 180 ? `${normalized.slice(0, 177)}...` : normalized);
    }
    return lines.join("\n");
  }

  function notifyForNewPendingRequests(currentPending) {
    if (!pendingSnapshotInitialized) {
      knownPendingRequestIds = new Set(currentPending.keys());
      pendingSnapshotInitialized = true;
      return;
    }

    if (!desktopNotificationsSupported() || Notification.permission !== "granted") {
      knownPendingRequestIds = new Set(currentPending.keys());
      return;
    }

    for (const [requestId, requestInfo] of currentPending.entries()) {
      if (knownPendingRequestIds.has(requestId)) {
        continue;
      }
      try {
        new Notification(`AgentFlow: ${requestInfo.title}`, {
          body: formatNotificationBody(requestInfo),
          tag: `agentflow-request-${requestId}`,
        });
      } catch (_err) {
        // Ignore notification API failures and keep the dashboard responsive.
      }
    }

    knownPendingRequestIds = new Set(currentPending.keys());
  }

  function postRefreshSync() {
    syncNotificationControls();
    notifyForNewPendingRequests(collectPendingRequests());
  }

  async function refreshSections() {
    const sections = document.querySelectorAll("[data-refresh-url]");
    if (!sections.length) {
      return;
    }

    await Promise.all(
      Array.from(sections).map(async (section) => {
        const refreshUrl = section.getAttribute("data-refresh-url");
        if (!refreshUrl) {
          return;
        }

        try {
          const response = await fetch(refreshUrl, { cache: "no-store" });
          if (!response.ok) {
            return;
          }
          section.innerHTML = await response.text();
        } catch (_err) {
          // Ignore transient refresh errors; next event/poll will retry.
        }
      })
    );

    postRefreshSync();
  }

  function attachEventStream() {
    if (typeof window.EventSource === "undefined") {
      return false;
    }

    const eventSource = new EventSource("/api/events");
    eventSource.onmessage = function () {
      void refreshSections();
    };
    eventSource.onerror = function () {
      // Keep stream open; browser will reconnect automatically.
    };
    return true;
  }

  async function submitInlineResponse(form, options) {
    const requestId = form.dataset.requestId;
    if (!requestId) {
      return;
    }
    const opts = options || {};

    const responseInput = form.querySelector("textarea[name='response_text']");
    const responderInput = form.querySelector("input[name='responder']");
    const statusEl = form.querySelector(".inline-response-status");
    if (!(responseInput instanceof HTMLTextAreaElement)) {
      return;
    }

    const responseText =
      typeof opts.responseText === "string" ? opts.responseText.trim() : responseInput.value.trim();
    if (!responseText) {
      if (statusEl instanceof HTMLElement) {
        statusEl.classList.add("error");
        statusEl.textContent = "Enter a response or use a quick reply.";
      }
      responseInput.focus();
      return;
    }

    const responder = responderInput instanceof HTMLInputElement ? responderInput.value || "human" : "human";
    const actionButtons = Array.from(form.querySelectorAll("button"));
    if (statusEl instanceof HTMLElement) {
      statusEl.classList.remove("error");
      statusEl.textContent = typeof opts.responseText === "string" ? "Sending quick response..." : "Sending response...";
    }
    for (const button of actionButtons) {
      button.disabled = true;
    }

    try {
      const response = await fetch(`/api/requests/${encodeURIComponent(requestId)}/respond`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        cache: "no-store",
        body: JSON.stringify({
          response_text: responseText,
          responder: responder,
        }),
      });

      if (!response.ok) {
        let detail = "";
        try {
          detail = (await response.text()).trim();
        } catch (_err) {
          detail = "";
        }
        const reason = detail ? `: ${detail}` : "";
        throw new Error(`Send failed (${response.status})${reason}`);
      }

      if (statusEl instanceof HTMLElement) {
        statusEl.textContent = "Sent. Waiting for agent ACK.";
      }
      responseInput.value = "";
      const details = form.closest("details");
      if (details instanceof HTMLDetailsElement) {
        details.open = false;
      }
      await refreshSections();
    } catch (err) {
      if (statusEl instanceof HTMLElement) {
        statusEl.classList.add("error");
        statusEl.textContent = err instanceof Error ? err.message : "Failed to send. Please retry.";
      }
    } finally {
      for (const button of actionButtons) {
        button.disabled = false;
      }
    }
  }

  async function dismissPendingRequest(requestId, statusEl) {
    if (!requestId) {
      return;
    }

    if (statusEl instanceof HTMLElement) {
      statusEl.classList.remove("error");
      statusEl.textContent = "Dismissing request...";
    }

    try {
      const response = await fetch(`/api/requests/${encodeURIComponent(requestId)}/dismiss`, {
        method: "POST",
        cache: "no-store",
      });
      if (!response.ok) {
        let detail = "";
        try {
          detail = (await response.text()).trim();
        } catch (_err) {
          detail = "";
        }
        const reason = detail ? `: ${detail}` : "";
        throw new Error(`Dismiss failed (${response.status})${reason}`);
      }

      const payload = await response.json();
      if (statusEl instanceof HTMLElement) {
        statusEl.textContent = payload.status === "DISMISSED" ? "Dismissed." : "Already handled.";
      }
      await refreshSections();
    } catch (err) {
      if (statusEl instanceof HTMLElement) {
        statusEl.classList.add("error");
        statusEl.textContent = err instanceof Error ? err.message : "Failed to dismiss. Please retry.";
      }
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.addEventListener("click", function (event) {
      const target = event.target;
      if (!(target instanceof Element)) {
        return;
      }

      const dismissButton = target.closest(".inline-dismiss-button");
      if (dismissButton instanceof HTMLButtonElement) {
        event.preventDefault();
        const requestId = dismissButton.dataset.requestId || "";
        const form = dismissButton.closest(".inline-response-form");
        const statusEl = form ? form.querySelector(".inline-response-status") : null;
        dismissButton.disabled = true;
        void dismissPendingRequest(requestId, statusEl).finally(function () {
          dismissButton.disabled = false;
        });
        return;
      }

      const quickButton = target.closest(".quick-response-button[data-quick-response]");
      if (quickButton instanceof HTMLButtonElement) {
        event.preventDefault();
        event.stopPropagation();
        const entry = quickButton.closest(".request-entry");
        const form = entry ? entry.querySelector(".inline-response-form") : null;
        if (!(form instanceof HTMLFormElement)) {
          return;
        }
        void submitInlineResponse(form, { responseText: quickButton.dataset.quickResponse || "" });
        return;
      }

      const button = target.closest("[data-enable-notifications]");
      if (!(button instanceof HTMLButtonElement)) {
        return;
      }

      event.preventDefault();
      void requestNotificationPermission();
      return;
    });

    document.addEventListener("click", function (event) {
      const target = event.target;
      if (!(target instanceof Element)) {
        return;
      }

      const settingsButton = target.closest("[data-open-notification-settings]");
      if (settingsButton instanceof HTMLButtonElement) {
        event.preventDefault();
        void openNotificationSettings();
        return;
      }

      const testButton = target.closest("[data-test-notification]");
      if (testButton instanceof HTMLButtonElement) {
        event.preventDefault();
        void sendTestNotification();
        return;
      }
    });

    document.addEventListener("submit", function (event) {
      const target = event.target;
      if (!(target instanceof HTMLFormElement) || !target.classList.contains("inline-response-form")) {
        return;
      }
      event.preventDefault();
      void submitInlineResponse(target);
    });

    postRefreshSync();

    const sseAttached = attachEventStream();
    if (!sseAttached) {
      setInterval(function () {
        void refreshSections();
      }, REFRESH_INTERVAL_MS);
    }
  });
})();

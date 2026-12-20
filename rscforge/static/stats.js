(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const SVG_NS = "http://www.w3.org/2000/svg";
  const state = { hours: 24, bucket: "hour", timer: null, active: false, loading: false };

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (character) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[character]));
  }

  function fmtNumber(value) {
    return Number(value || 0).toLocaleString("ru-RU");
  }

  function fmtBytes(value) {
    let size = Number(value || 0);
    if (!size) return "0";
    const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
    let index = 0;
    while (size >= 1024 && index < units.length - 1) {
      size /= 1024;
      index += 1;
    }
    return `${size >= 10 || index === 0 ? size.toFixed(0) : size.toFixed(1)} ${units[index]}`;
  }

  async function request(path, timeoutMs = 60000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(path, {
        cache: "no-store",
        signal: controller.signal,
      });
      const contentType = response.headers.get("content-type") || "";
      const data = contentType.includes("application/json")
        ? await response.json()
        : await response.text();
      if (!response.ok) {
        const message = data && data.detail !== undefined ? data.detail : data;
        throw new Error(message || `HTTP ${response.status}`);
      }
      return data;
    } catch (error) {
      if (error && error.name === "AbortError") {
        throw new Error(`Таймаут запроса: ${path}`);
      }
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  function showError(error) {
    const element = $("#toast");
    if (!element) return;
    element.textContent = error instanceof Error ? error.message : String(error);
    element.className = "toast err";
    element.hidden = false;
  }

  function svgElement(name, attributes = {}, text = null) {
    const node = document.createElementNS(SVG_NS, name);
    for (const [key, value] of Object.entries(attributes)) {
      node.setAttribute(key, String(value));
    }
    if (text !== null) node.textContent = text;
    return node;
  }

  function renderStatus(data) {
    const netflow = data.netflow || {};
    const dhcp = data.dhcp || {};
    let netflowClass = "warn";
    let netflowText = "NetFlow: выключен";
    if (netflow.listening) {
      netflowClass = "ok";
      netflowText =
        `NetFlow: слушает UDP ${netflow.bound_port ?? netflow.port ?? "?"}` +
        ` · datagram: ${fmtNumber(netflow.datagrams_received)}` +
        ` · записей: ${fmtNumber(netflow.records_stored)}`;
    } else if (netflow.enabled) {
      netflowText = `NetFlow: не слушает${netflow.last_error ? ` (${netflow.last_error})` : ""}`;
    }

    let dhcpClass = "warn";
    let dhcpText = "DHCP-опрос: не настроен";
    if (dhcp.configured) {
      dhcpClass = dhcp.last_error ? "err" : "ok";
      dhcpText = `DHCP-опрос: ${dhcp.leases ?? 0} аренд` +
        (dhcp.last_poll_at ? ` · ${new Date(dhcp.last_poll_at).toLocaleTimeString("ru-RU")}` : "") +
        (dhcp.last_error ? ` · ${dhcp.last_error}` : "");
    }

    $("#stats-status").innerHTML =
      `<span class="${netflowClass}">${escapeHtml(netflowText)}</span>` +
      `<span class="${dhcpClass}">${escapeHtml(dhcpText)}</span>` +
      `<span class="muted">Хранение: ${escapeHtml(data.retention_minutes)} мин</span>`;
  }

  function renderCards(data) {
    const flows = data.flows || {};
    const devices = data.devices || {};
    const cards = [
      ["Совпадений", fmtNumber(flows.hits ?? flows.records)],
      ["Пакетов", fmtNumber(flows.packets)],
      ["Трафик", fmtBytes(flows.octets)],
      ["Устройств", `${fmtNumber(devices.active)} / ${fmtNumber(devices.known)}`],
    ];
    $("#stats-cards").innerHTML = cards.map(
      ([label, value]) =>
        `<div class="stat-card"><span class="label">${escapeHtml(label)}</span>` +
        `<span class="value">${escapeHtml(value)}</span></div>`
    ).join("");
  }

  function renderTimeseries(data) {
    const container = $("#stats-chart");
    const points = data.points || [];
    if (!points.length || !points.some((point) => Number(point.octets) > 0)) {
      container.innerHTML = `<div class="empty">Нет данных за выбранный период</div>`;
      return;
    }

    const width = 720;
    const height = 180;
    const padding = 10;
    const max = Math.max(...points.map((point) => Number(point.octets) || 0), 1);
    const svg = svgElement("svg", {
      viewBox: `0 0 ${width} ${height}`,
      preserveAspectRatio: "none",
      role: "img",
      "aria-label": "Трафик по совпадениям с address-list",
    });

    for (let step = 1; step <= 4; step += 1) {
      const y = padding + ((height - padding * 2) * step) / 4;
      svg.appendChild(
        svgElement("line", {
          x1: 0,
          y1: y,
          x2: width,
          y2: y,
          stroke: "var(--border)",
          "stroke-width": 1,
        })
      );
    }

    const slot = width / points.length;
    const barWidth = Math.max(1, slot - 1);
    points.forEach((point, index) => {
      const value = Number(point.octets) || 0;
      const barHeight = (value / max) * (height - padding * 2);
      const rect = svgElement("rect", {
        x: index * slot,
        y: height - padding - barHeight,
        width: barWidth,
        height: barHeight,
        fill: "var(--accent)",
        rx: 1,
      });
      rect.appendChild(
        svgElement(
          "title",
          {},
          `${point.ts} · ${fmtBytes(value)} · ${fmtNumber(point.flows)} совпадений`
        )
      );
      svg.appendChild(rect);
    });

    container.replaceChildren(svg);
  }

  function renderDevices(data) {
    const body = $("#stats-devices-body");
    const items = data.items || [];
    if (!items.length) {
      body.innerHTML = `<tr><td colspan="5" class="empty">Нет совпадений за выбранный период</td></tr>`;
      return;
    }
    body.innerHTML = items.map((item) => {
      const top = (item.top_domains || [])[0];
      const name = item.hostname || item.ip;
      const detail = item.mac && item.mac !== name ? `<div class="muted small mono">${escapeHtml(item.mac)}</div>` : "";
      const domain = top
        ? `${escapeHtml(top.domain)} <span class="muted small">(${fmtNumber(top.flows)})</span>`
        : "—";
      return `
        <tr>
          <td><div class="strong">${escapeHtml(name)}</div>${detail}</td>
          <td>${fmtNumber(item.flows)}</td>
          <td>${fmtNumber(item.packets)}</td>
          <td>${fmtBytes(item.octets)}</td>
          <td>${domain}</td>
        </tr>
      `;
    }).join("");
  }

  function renderLists(data) {
    const body = $("#stats-lists-body");
    const items = data.items || [];
    if (!items.length) {
      body.innerHTML = `<tr><td colspan="5" class="empty">Нет совпадений с картой адресов</td></tr>`;
      return;
    }
    body.innerHTML = items.map((item) => {
      const ips = item.ips || [];
      const shown = ips.slice(0, 2).map(escapeHtml).join(", ");
      const more = ips.length > 2 ? ` +${ips.length - 2}` : "";
      return `
        <tr>
          <td class="strong">${escapeHtml(item.domain)}</td>
          <td class="mono small">${escapeHtml(shown)}${escapeHtml(more)}</td>
          <td>${fmtNumber(item.flows)}</td>
          <td>${fmtNumber(item.packets)}</td>
          <td>${fmtBytes(item.octets)}</td>
        </tr>
      `;
    }).join("");
  }

  async function loadDashboard() {
    if (state.loading) return;
    state.loading = true;
    const query = `hours=${state.hours}`;
    try {
      const [summary, devices, lists, timeseries] = await Promise.allSettled([
        request(`/api/stats/summary?${query}`),
        request(`/api/stats/devices?${query}&limit=20`),
        request(`/api/stats/lists?${query}&limit=20`),
        request(`/api/stats/timeseries?${query}&bucket=${state.bucket}`),
      ]);

      const errors = [];
      if (summary.status === "fulfilled") {
        renderStatus(summary.value);
        renderCards(summary.value);
      } else {
        errors.push(summary.reason);
      }
      if (devices.status === "fulfilled") {
        renderDevices(devices.value);
      } else {
        errors.push(devices.reason);
      }
      if (lists.status === "fulfilled") {
        renderLists(lists.value);
      } else {
        errors.push(lists.reason);
      }
      if (timeseries.status === "fulfilled") {
        renderTimeseries(timeseries.value);
      } else {
        errors.push(timeseries.reason);
      }
      if (errors.length) {
        showError(errors[0]);
      } else {
        const toast = $("#toast");
        if (toast) toast.hidden = true;
      }
    } finally {
      state.loading = false;
    }
  }

  function stopAutoRefresh() {
    if (state.timer !== null) {
      clearInterval(state.timer);
      state.timer = null;
    }
  }

  function startAutoRefresh() {
    stopAutoRefresh();
    state.timer = setInterval(() => {
      loadDashboard().catch(showError);
    }, 60000);
  }

  document.addEventListener("click", (event) => {
    const tab = event.target.closest(".tab");
    if (!tab) return;
    state.active = tab.dataset.tab === "stats";
    if (state.active) {
      loadDashboard().catch(showError);
      startAutoRefresh();
    } else {
      stopAutoRefresh();
    }
  });

  $("#stats-hours").addEventListener("change", (event) => {
    state.hours = Number(event.target.value);
    loadDashboard().catch(showError);
  });
  $("#stats-bucket").addEventListener("change", (event) => {
    state.bucket = event.target.value;
    loadDashboard().catch(showError);
  });
  $("#stats-refresh").addEventListener("click", () => {
    loadDashboard().catch(showError);
  });
})();

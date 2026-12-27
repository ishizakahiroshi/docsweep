/* docsweep — 右ペイン本文プレビュー/編集（Ctrl+S + mtime トラッキング）。
   - カードを選択したら GET /preview で HTML を取得（既存ルートを再利用）
   - 編集タブは textarea。保存時に mtime を expected_mtime に乗せる
   - 409 Conflict（mtime 不一致）なら警告ダイアログ */
(function () {
  "use strict";

  const TOKEN = document.body.dataset.token || "";
  let currentPath = null;
  let currentMtime = null;
  // 生 MD を読めたときだけ true。読めなかった文書は保存しない（プレビューの文字列や
  // 失敗の文言で本文を置き換えない）。
  let editable = false;
  // 読み込みの連番。カードを素早く切り替えたとき、古い応答を新しいカードに入れない。
  let loadSeq = 0;
  // 同じ読み込みに対する保存は一度に 1 件。応答待ちの間も編集は許す。
  let savingSeq = null;
  let saveUnconfirmed = false;
  // 読み込んだ原文、または保存を確認できた送信時点の本文。
  let originalContent = "";

  function $(sel) { return document.querySelector(sel); }

  function setTab(name) {
    document.querySelectorAll(".ep-tab").forEach((t) => {
      const on = t.dataset.tab === name;
      t.classList.toggle("on", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll("[data-tabpanel]").forEach((p) => {
      p.hidden = p.dataset.tabpanel !== name;
    });
  }

  async function loadPreviewHtml(path) {
    const url = "/preview?path=" + encodeURIComponent(path);
    const res = await fetch(url, { headers: { "X-Docsweep-Token": TOKEN } });
    if (!res.ok) return null;
    return await res.text();
  }

  async function loadRawContent(path) {
    // GET /api/cards/raw が生 MD と mtime を JSON で返す（読み取り専用・スコープ境界チェック付き）。
    // 編集 textarea にはここで取れた原文をそのまま入れる（HTML レンダリング後のテキストを使うと
    // 保存時に Markdown 構造が壊れるため）。
    const url = "/api/cards/raw?path=" + encodeURIComponent(path);
    const res = await fetch(url, { headers: { "X-Docsweep-Token": TOKEN } });
    if (!res.ok) return null;
    return await res.json().catch(() => null);
  }

  async function loadDetail(path) {
    // OKF 詳細（tags/owner/related/review_status/last_reviewed + 逆参照）を取りに行く。
    // frontmatter 無しファイルでも 200 で空値が返るので、UI は常に編集可能な状態で出す。
    const url = "/api/cards/detail?path=" + encodeURIComponent(path);
    const res = await fetch(url, { headers: { "X-Docsweep-Token": TOKEN } });
    if (!res.ok) return null;
    return await res.json().catch(() => null);
  }

  function fillOkfPane(detail) {
    const section = document.querySelector(".ep-okf");
    if (!section) return;
    section.hidden = false;
    const owner = section.querySelector("[data-bind='owner']");
    const tags = section.querySelector("[data-bind='tags']");
    const related = section.querySelector("[data-bind='related']");
    const reviewStatus = section.querySelector("[data-bind='review_status']");
    const lastReviewed = section.querySelector("[data-bind='last_reviewed']");
    const status = section.querySelector("[data-bind='okf-status']");
    if (owner) owner.value = (detail && detail.owner) || "";
    if (tags) tags.value = (detail && detail.tags || []).join(", ");
    if (related) related.value = (detail && detail.related || []).join(", ");
    if (reviewStatus) reviewStatus.value = (detail && detail.review_status) || "";
    if (lastReviewed) lastReviewed.textContent = (detail && detail.last_reviewed) || "—";
    if (status) status.textContent = "";

    const wrap = section.querySelector("[data-bind='backrefs']");
    const list = section.querySelector("[data-bind='backref-list']");
    const backrefs = (detail && detail.backrefs) || [];
    if (list) list.innerHTML = "";
    if (backrefs.length > 0 && list && wrap) {
      wrap.hidden = false;
      backrefs.forEach((b) => {
        const li = document.createElement("li");
        const stateSpan = document.createElement("span");
        stateSpan.className = "br-state";
        stateSpan.textContent = b.state_label || "[?]";
        const nameSpan = document.createElement("span");
        nameSpan.textContent = b.name + " — " + (b.title || "");
        li.appendChild(stateSpan);
        li.appendChild(nameSpan);
        list.appendChild(li);
      });
    } else if (wrap) {
      wrap.hidden = true;
    }
  }

  // 本文の編集欄に、まだ保存していない変更があるか。
  function isDirty() {
    const ta = $(".ep-textarea");
    return !!ta && editable && (savingSeq === loadSeq || saveUnconfirmed || ta.value !== originalContent);
  }

  // 原文を編集欄へ入れる。textarea は改行を LF にそろえるので、差分の基準には入れた後の値を使う
  // （CRLF の文書で全行が変更に見えないように。保存時にサーバーが元の改行へ戻す）。
  function fillEditor(raw) {
    const ta = $(".ep-textarea");
    if (!ta) return;
    ta.value = raw.content;
    originalContent = ta.value;
    saveUnconfirmed = false;
    editable = true;
    ta.disabled = false;
    if (raw.mtime) currentMtime = String(raw.mtime);
  }

  // owner / tags などを保存したあと、編集欄の原文も読み直す。古い原文のまま本文を保存すると、
  // 先に保存した項目が消える。
  async function refreshEditor() {
    const path = currentPath;
    const seq = loadSeq;
    const raw = await loadRawContent(path).catch(() => null);
    if (seq !== loadSeq || isDirty()) return;
    if (raw && typeof raw.content === "string") {
      fillEditor(raw);
      return;
    }
    editable = false;
    originalContent = "";
    const ta = $(".ep-textarea");
    if (ta) {
      ta.value = "";
      ta.disabled = true;
      ta.placeholder = DS_T("edit_unavailable");
    }
  }

  window.addEventListener("beforeunload", (e) => {
    if (isDirty()) e.preventDefault();
  });

  async function loadEditPane(card) {
    if (!card) return;
    if (isDirty() && !window.confirm(DS_T("discard_confirm"))) return;
    const seq = ++loadSeq;
    currentPath = card.dataset.path;
    currentMtime = card.dataset.mtime;
    // 読み込みが終わるまでは編集も保存もさせない。
    editable = false;
    originalContent = "";
    const taInit = $(".ep-textarea");
    if (taInit) {
      taInit.value = "";
      taInit.disabled = true;
      taInit.readOnly = false;
      taInit.placeholder = "";
    }
    const pathLabel = $(".ep-path");
    if (pathLabel) pathLabel.textContent = currentPath;
    const workpackBtn = document.querySelector(".ep-workpack");
    if (workpackBtn) {
      workpackBtn.hidden = !currentPath;
      workpackBtn.dataset.path = currentPath || "";
    }
    const mtimeLabel = $(".ep-mtime");
    if (mtimeLabel) mtimeLabel.textContent = DS_T("mtime_label", currentMtime);

    // プレビュー / 生 MD / OKF 詳細を並列取得（最後のは C4 で新設）。
    const [html, raw, detail] = await Promise.all([
      loadPreviewHtml(currentPath),
      loadRawContent(currentPath),
      loadDetail(currentPath),
    ]);
    // 待っている間に別のカードが選ばれたら、この結果は捨てる。
    if (seq !== loadSeq) return;
    fillOkfPane(detail);
    const previewEl = $(".ep-preview");
    if (previewEl) previewEl.innerHTML = html || ("<p>" + DS_T("preview_failed") + "</p>");

    const ta = $(".ep-textarea");
    if (ta) {
      if (raw && typeof raw.content === "string") {
        // raw の mtime を優先する（カードの dataset.mtime は board レンダリング時点・最新ではない）。
        fillEditor(raw);
        if (mtimeLabel) mtimeLabel.textContent = DS_T("mtime_label", currentMtime);
      } else {
        // 生 MD を取れなければ編集させない（プレビューの文字列で本文を置き換えない）。
        ta.value = "";
        ta.placeholder = DS_T("edit_unavailable");
      }
    }
  }
  window.__docsweepLoadEditPane = loadEditPane;

  function simpleDiffPreview(oldText, newText) {
    // 行単位の簡易 diff（+/- のみ・UX W3 / P16）
    const a = (oldText || "").split("\n");
    const b = (newText || "").split("\n");
    const max = Math.max(a.length, b.length);
    const lines = [];
    let changed = 0;
    for (let i = 0; i < max; i++) {
      const L = a[i];
      const R = b[i];
      if (L === R) continue;
      if (L !== undefined && R === undefined) { lines.push("- " + L); changed++; }
      else if (L === undefined && R !== undefined) { lines.push("+ " + R); changed++; }
      else { lines.push("- " + L); lines.push("+ " + R); changed++; }
      if (lines.length > 40) { lines.push("…"); break; }
    }
    return { changed: changed, text: lines.join("\n") };
  }

  async function savedAsSent(sp, body) {
    if (!Number.isFinite(body?.new_mtime) || !/^[0-9a-f]{64}$/.test(body.new_sha256)) return false;
    const content = sp.get("content");
    if (!globalThis.crypto?.subtle) {
      // Web Crypto が使えない場合だけ、編集欄には触れずに保存結果を読み返す。
      const raw = await loadRawContent(sp.get("path"));
      return raw?.mtime === body.new_mtime && raw.content.replace(/\r\n/g, "\n") === content;
    }
    const matches = async (text) => {
      const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
      return Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, "0")).join("") === body.new_sha256;
    };
    // サーバーが元の文書に合わせて改行を CRLF に戻す場合もある。
    return await matches(content) || (content.includes("\n") && matches(content.replace(/\n/g, "\r\n")));
  }

  async function saveContent() {
    if (!currentPath || !editable) return;
    const ta = $(".ep-textarea");
    if (!ta || ta.readOnly || savingSeq === loadSeq) return;
    const content = ta.value;
    // 保存前 diff プレビュー（必須・P16）
    if (originalContent !== content) {
      const d = simpleDiffPreview(originalContent, content);
      const msg = (d.changed
        ? (DS_T("save_diff_head", d.changed) + "\n\n" + (d.text || DS_T("save_diff_structural")) + "\n\n")
        : "") + DS_T("save_confirm");
      if (!window.confirm(msg)) return;
    }
    const sp = new URLSearchParams();
    sp.set("token", TOKEN);
    sp.set("path", currentPath);
    sp.set("content", content);
    sp.set("expected_mtime", currentMtime || "");
    const seq = loadSeq;
    savingSeq = seq;
    let res, body, confirmed;
    try {
      res = await fetch("/api/cards/content", {
        method: "POST",
        headers: { "X-Docsweep-Token": TOKEN, "Content-Type": "application/x-www-form-urlencoded" },
        body: sp.toString(),
      });
      body = await res.json().catch(() => null);
      if (seq !== loadSeq) return;
      confirmed = res.ok && await savedAsSent(sp, body);
    } catch {
      confirmed = false;
    } finally {
      if (savingSeq === seq) savingSeq = null;
    }
    if (seq !== loadSeq) return;
    if (res?.status === 409) {
      window.alert(DS_T("save_conflict"));
      return;
    }
    if (res && !res.ok) {
      window.alert(DS_T("save_failed", body && body.detail ? body.detail : DS_T("http_status", res.status)));
      return;
    }
    if (!confirmed) {
      saveUnconfirmed = true;
      window.alert(DS_T("save_unconfirmed"));
      return;
    }
    saveUnconfirmed = false;
    currentMtime = String(body.new_mtime);
    originalContent = content;
    const mtimeLabel = $(".ep-mtime");
    if (mtimeLabel) mtimeLabel.textContent = DS_T(isDirty() ? "mtime_label" : "saved_mtime", currentMtime);
    if (body.warnings && body.warnings.length) {
      window.alert(DS_T("saved_with_warnings") + "\n" + body.warnings.join("\n"));
    }
    if (typeof window.__docsweepReloadBoard === "function") {
      window.__docsweepReloadBoard();
    }
  }

  // 項目更新から原文の再読込までだけ本文を保護する。別の読み込みのロックは解除しない。
  async function withReadOnlyBody(update) {
    const ta = $(".ep-textarea");
    if (!currentPath || !editable || !ta || ta.readOnly) return;
    const seq = loadSeq;
    ta.readOnly = true;
    try {
      await update(seq);
    } finally {
      if (seq === loadSeq) ta.readOnly = false;
    }
  }

  async function postFieldChange(seq, url, params, mtime) {
    const sp = new URLSearchParams(params);
    sp.set("token", TOKEN);
    sp.set("path", currentPath);
    if (mtime) sp.set("expected_mtime", mtime);
    const res = await fetch(url, {
      method: "POST",
      headers: { "X-Docsweep-Token": TOKEN, "Content-Type": "application/x-www-form-urlencoded" },
      body: sp.toString(),
    }).catch(() => null);
    const body = res && await res.json().catch(() => null);
    if (seq !== loadSeq) return null;
    if (!res || (res.ok && !body)) {
      window.alert(DS_T("save_unconfirmed"));
      return null;
    }
    if (url === "/api/cards/frontmatter" && res.status === 409) {
      window.alert(DS_T("fm_save_conflict"));
      return null;
    }
    if (!res.ok) {
      window.alert(DS_T(url === "/api/cards/claim" ? "claim_failed" : "fm_save_failed",
        body?.detail || DS_T("http_status", res.status)));
      return null;
    }
    return body;
  }

  async function saveOkf() {
    const section = document.querySelector(".ep-okf");
    if (!section) return;
    if (isDirty()) { window.alert(DS_T("save_body_first")); return; }
    const owner = section.querySelector("[data-bind='owner']").value || "";
    const tags = section.querySelector("[data-bind='tags']").value || "";
    const related = section.querySelector("[data-bind='related']").value || "";
    const reviewStatus = section.querySelector("[data-bind='review_status']").value || "";
    const status = section.querySelector("[data-bind='okf-status']");
    await withReadOnlyBody(async (seq) => {
      // 項目間だけで mtime を引き継ぎ、本文の基準は原文を読み直してから更新する。
      let lastOk = null;
      for (const [field, value] of [["owner", owner], ["tags", tags], ["related", related], ["review_status", reviewStatus]]) {
        const r = await postFieldChange(seq, "/api/cards/frontmatter", { field, value }, lastOk?.new_mtime ?? currentMtime);
        if (seq !== loadSeq) return;
        if (r === null) {
          if (status) status.textContent = DS_T("okf_aborted", field);
          if (lastOk) await refreshEditor();
          return;
        }
        lastOk = r;
      }
      await refreshEditor();
      if (seq !== loadSeq || !editable || isDirty()) return;
      if (status) status.textContent = DS_T("okf_saved", currentMtime);
      if (typeof window.__docsweepReloadBoard === "function") {
        window.__docsweepReloadBoard();
      }
    });
  }

  async function claim(unclaim) {
    if (!currentPath) return;
    if (isDirty()) { window.alert(DS_T("save_body_first")); return; }
    await withReadOnlyBody(async (seq) => {
      const params = unclaim ? { unclaim: "true" } : {};
      const body = await postFieldChange(seq, "/api/cards/claim", params, currentMtime);
      if (seq !== loadSeq || !body) return;
      const ownerInput = document.querySelector(".ep-okf [data-bind='owner']");
      if (ownerInput) ownerInput.value = body.owner || "";
      await refreshEditor();
      if (seq !== loadSeq || !editable || isDirty()) return;
      if (typeof window.__docsweepReloadBoard === "function") {
        window.__docsweepReloadBoard();
      }
    });
  }

  // プレビューの「エディタで開く」「フォルダを開く」。
  async function openOutside(action, path) {
    const sp = new URLSearchParams();
    sp.set("token", TOKEN);
    sp.set("path", path);
    const res = await fetch(action === "open" ? "/api/open" : "/api/reveal", {
      method: "POST",
      headers: { "X-Docsweep-Token": TOKEN, "Content-Type": "application/x-www-form-urlencoded" },
      body: sp.toString(),
    });
    if (res.ok) return;
    const body = await res.json().catch(() => null);
    window.alert(DS_T("open_failed", body && body.detail ? body.detail : DS_T("http_status", res.status)));
  }

  document.addEventListener("click", (e) => {
    const outside = e.target.closest
      && e.target.closest(".ep-preview [data-action='open'], .ep-preview [data-action='reveal']");
    if (outside) {
      e.preventDefault();
      openOutside(outside.dataset.action, outside.dataset.path || currentPath);
      return;
    }
    const tab = e.target.closest && e.target.closest(".ep-tab");
    if (tab) { setTab(tab.dataset.tab); return; }
    const saveBtn = e.target.closest && e.target.closest("[data-action='save-content']");
    if (saveBtn) { e.preventDefault(); saveContent(); return; }
    const okfBtn = e.target.closest && e.target.closest("[data-action='save-okf']");
    if (okfBtn) { e.preventDefault(); saveOkf(); return; }
    const claimBtn = e.target.closest && e.target.closest("[data-action='claim']");
    if (claimBtn) { e.preventDefault(); claim(false); return; }
    const unclaimBtn = e.target.closest && e.target.closest("[data-action='unclaim']");
    if (unclaimBtn) { e.preventDefault(); claim(true); return; }
  });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "S")) {
      // 本文を保存するのは、編集タブが表示中で、フォーカスが本文の編集欄（.ep-editor）の中に
      // あるときだけ（OKF の入力欄やタブのボタンからは本文を保存しない）。
      const inEditor = e.target.closest && e.target.closest(".ep-editor");
      if (inEditor && !inEditor.hidden) {
        e.preventDefault();
        saveContent();
      }
    }
  });
})();

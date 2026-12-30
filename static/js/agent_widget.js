/**
 * DECSI Assist — floating assistant window.
 * - Replies are drawn with a small, safe formatter (bold, bullets, code, links); no HTML from the server.
 * - Links are only made clickable for this hub's own pages; anything else stays plain text.
 * - Tool results arrive as structured data and are drawn as cards (loan rows, figures, one loan).
 * - Restores the conversation from the server when reopened; changes wait for Confirm.
 */
(function () {
  'use strict';

  var TOOL_LABELS = {
    my_work: 'Checked your queue',
    loan_summary: 'Read the loan file',
    find_loans: 'Searched loans',
    process_rules: 'Read the approval rules',
    pipeline_report: 'Built a pipeline report',
    loan_ageing: 'Checked stage ages',
    turnaround: 'Read stage turnaround',
    committee_memo: 'Draft committee memo',
    peer_checks: 'Compare with similar loans',
    portfolio_summary: 'Read portfolio figures',
    committee_queue: 'Checked your committee queue',
    risk_queue: 'Checked the risk queue',
    legal_queue: 'Checked the legal queue',
    document_checklist: 'Checked documents',
    file_blockers: 'Checked what blocks the file',
    read_appraisal: 'Read the appraisal',
    register_collateral: 'Collateral placeholder',
    lookup_workspace: 'Looked up your workspace',
    get_story: 'Read the draft',
    update_story: 'Updated the draft',
    clear_story: 'Cleared the draft',
    commit_story: 'Loan application',
    bootstrap_loan: 'Loan application',
  };
  var STATUS_LABELS = { ok: 'On time', due_soon: 'Due soon', overdue: 'Overdue', escalated: 'Escalated', check: 'Check', unusual: 'Unusual' };

  function ready(fn) {
    if (document.readyState !== 'loading') fn();
    else document.addEventListener('DOMContentLoaded', fn);
  }
  function csrfToken(fallback) {
    if (fallback) return fallback;
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function icon(path) {
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    var p = document.createElementNS(ns, 'path');
    p.setAttribute('d', path);
    svg.appendChild(p);
    return svg;
  }
  var ICON_CHECK = 'M5 12l5 5L20 7';
  var ICON_X = 'M6 6l12 12M18 6L6 18';
  var ICON_ARROW = 'M5 12h14M13 6l6 6-6 6';
  var ICON_COPY = 'M9 9h10v10H9zM5 15V5h10';

  /* Only this hub's own pages become links. */
  function safeHref(raw) {
    if (!raw) return null;
    try {
      var u = new URL(raw, window.location.origin);
      if (u.origin !== window.location.origin) return null;
      if (u.pathname.indexOf('/hub/') !== 0 && u.pathname.indexOf('/static/') !== 0) return null;
      return u.pathname + u.search + u.hash;
    } catch (e) {
      return null;
    }
  }
  function linkLabel(path) {
    if (/loan_request_detail\//.test(path)) return 'Open loan';
    if (/reports\/loan_ageing/.test(path)) return 'Loan ageing list';
    if (/reports\/management/.test(path)) return 'Management report';
    if (/reports\/turnaround/.test(path)) return 'Turnaround report';
    if (/committee_memo\//.test(path)) return 'Open committee memo';
    if (/unusual_files/.test(path)) return 'Unusual files report';
    if (/export|xlsx|excel/i.test(path)) return 'Download Excel';
    if (/view_loan_requests_manager/.test(path)) return 'Committee queue';
    if (/appraisal/.test(path)) return 'Open appraisal';
    return 'Open page';
  }

  /* Inline: **bold**, `code`, [text](url), bare /hub/ paths and same-site URLs. */
  function appendInline(parent, text) {
    var re = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\([^)\s]+\)|https?:\/\/[^\s)]+|\/hub\/[^\s)]*)/g;
    var last = 0;
    var m;
    while ((m = re.exec(text))) {
      if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
      var tok = m[0];
      if (tok.indexOf('**') === 0) {
        parent.appendChild(el('strong', null, tok.slice(2, -2)));
      } else if (tok.charAt(0) === '`') {
        parent.appendChild(el('code', null, tok.slice(1, -1)));
      } else {
        var label = null;
        var href = tok;
        var md = /^\[([^\]]+)\]\(([^)\s]+)\)$/.exec(tok);
        if (md) {
          label = md[1];
          href = md[2];
        }
        var trail = '';
        if (!md) {
          var t = /[.,;:]+$/.exec(href);
          if (t) {
            trail = t[0];
            href = href.slice(0, -trail.length);
          }
        }
        var safe = safeHref(href);
        if (safe) {
          var a = el('a', null, label || linkLabel(safe));
          a.href = safe;
          parent.appendChild(a);
        } else {
          parent.appendChild(document.createTextNode(label || href));
        }
        if (trail) parent.appendChild(document.createTextNode(trail));
      }
      last = m.index + tok.length;
    }
    if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
  }

  /* Block: paragraphs and bullet lists ("- ", "• ", "* ", "1. "). */
  function renderRich(container, text) {
    var lines = String(text || '').replace(/\r/g, '').split('\n');
    var para = [];
    var list = null;
    function flushPara() {
      if (!para.length) return;
      var p = el('p');
      para.forEach(function (ln, i) {
        if (i) p.appendChild(el('br'));
        appendInline(p, ln);
      });
      container.appendChild(p);
      para = [];
    }
    lines.forEach(function (line) {
      var b = /^\s*(?:[-•*·]|\d+[.)])\s+(.*)$/.exec(line);
      if (b) {
        flushPara();
        if (!list) {
          list = el('ul');
          container.appendChild(list);
        }
        var li = el('li');
        appendInline(li, b[1]);
        list.appendChild(li);
      } else if (!line.trim()) {
        flushPara();
        list = null;
      } else {
        list = null;
        para.push(line);
      }
    });
    flushPara();
  }

  function fmtMoney(v) {
    var n = Number(v || 0);
    return 'ETB ' + n.toLocaleString(undefined, { maximumFractionDigits: 0 });
  }

  /* ---------- cards */
  function rowCard(it) {
    var href = safeHref(it.detail_url);
    var row = el(href ? 'a' : 'div', 'dai-row');
    if (href) row.href = href;
    var title = el('div', 'dai-row-title', it.loan_request_id || '');
    if (it.applicant_name) title.appendChild(el('small', null, it.applicant_name));
    row.appendChild(title);
    var status = it.status || 'ok';
    row.appendChild(el('span', 'dai-badge is-' + status, STATUS_LABELS[status] || status));
    var subBits = [];
    if (it.stage || it.level) subBits.push(it.level || it.stage);
    if (it.days_in_stage != null && it.limit_days) subBits.push('day ' + it.days_in_stage + ' of ' + it.limit_days);
    if (it.branch) subBits.push(it.branch);
    if (it.amount_requested) subBits.push(fmtMoney(it.amount_requested));
    row.appendChild(el('div', 'dai-row-sub', subBits.join(' · ')));
    if (it.limit_days) {
      var meter = el('div', 'dai-meter is-' + status);
      var bar = el('i');
      bar.style.width = Math.min(100, Math.round((100 * (it.days_in_stage || 0)) / (it.limit_days * 2))) + '%';
      meter.appendChild(bar);
      meter.title = 'Full bar = escalation point';
      row.appendChild(meter);
    }
    return row;
  }

  function moreFooter(data, shown) {
    var href = safeHref(data.more_url);
    var total = data.items_total || shown;
    if (!href && total <= shown) return null;
    var foot = el('div', 'dai-more', total > shown ? 'Showing ' + shown + ' of ' + total : '');
    if (href) {
      var a = el('a', null, linkLabel(href) + ' →');
      a.href = href;
      foot.appendChild(a);
    }
    return foot;
  }

  function kpiCard(data) {
    var box = el('div', 'dai-cards');
    var grid = el('div', 'dai-kpis');
    (data.kpis || []).forEach(function (k) {
      var tile = el('div', 'dai-kpi' + (k.tone ? ' is-' + k.tone : ''));
      tile.appendChild(el('div', 'dai-kpi-label', k.label));
      tile.appendChild(el('div', 'dai-kpi-value', k.value));
      if (k.hint) tile.appendChild(el('div', 'dai-kpi-hint', k.hint));
      grid.appendChild(tile);
    });
    box.appendChild(grid);
    var href = safeHref(data.more_url);
    if (data.scope || href) {
      var foot = el('div', 'dai-more', data.scope || '');
      if (href) {
        var a = el('a', null, linkLabel(href) + ' →');
        a.href = href;
        foot.appendChild(a);
      }
      box.appendChild(foot);
    }
    return box;
  }

  function loanCard(l) {
    var box = el('div', 'dai-cards');
    var body = el('div', 'dai-loan');
    var head = el('div', 'dai-loan-head');
    var left = el('div');
    left.appendChild(el('strong', null, l.loan_request_id || ''));
    left.appendChild(el('span', null, [l.applicant_name, l.branch, fmtMoney(l.amount_requested)].filter(Boolean).join(' · ')));
    head.appendChild(left);
    var now = (l.stages_now || [])[0];
    if (now) head.appendChild(el('span', 'dai-badge is-' + now.status, STATUS_LABELS[now.status] || now.status));
    body.appendChild(head);
    var dl = el('dl', 'dai-facts');
    function fact(k, v) {
      if (v == null || v === '') return;
      dl.appendChild(el('dt', null, k));
      var dd = el('dd');
      if (v instanceof Node) dd.appendChild(v);
      else dd.textContent = v;
      dl.appendChild(dd);
    }
    (l.stages_now || []).forEach(function (s) {
      fact('Stage', s.stage + ' · day ' + s.days + ' of ' + s.limit);
    });
    fact('Officer', l.loan_officer);
    fact('Committee', (l.committee_status || '') + (l.current_committee_level ? ' · ' + l.current_committee_level : ''));
    if ((l.approval_chain_for_amount || []).length) {
      var chain = el('span', 'dai-chain');
      l.approval_chain_for_amount.forEach(function (c, i) {
        if (i) chain.appendChild(icon(ICON_ARROW));
        chain.appendChild(el('span', null, c));
      });
      fact('Approval path', chain);
    }
    fact('Risk / legal', (l.risk_cleared ? 'Risk cleared' : 'Risk not cleared') + ' · ' + (l.legal_cleared ? 'legal cleared' : 'legal not cleared'));
    body.appendChild(dl);
    var href = safeHref(l.detail_url);
    if (href) {
      var a = el('a', 'dai-open', 'Open loan file');
      a.href = href;
      a.appendChild(icon(ICON_ARROW));
      body.appendChild(a);
    }
    box.appendChild(body);
    return box;
  }

  function stagesCard(d) {
    var box = el('div', 'dai-cards');
    d.stages.forEach(function (st) {
      var over = st.limit_days && st.median_days > st.limit_days;
      var status = over ? 'overdue' : (st.within_limit_pct != null && st.within_limit_pct < 80 ? 'due_soon' : 'ok');
      var row = el('div', 'dai-row');
      row.appendChild(el('div', 'dai-row-title', st.stage));
      row.appendChild(el('span', 'dai-badge is-' + status, st.median_days + ' d'));
      var bits = [];
      if (st.limit_days) bits.push('limit ' + st.limit_days + ' d');
      if (st.within_limit_pct != null) bits.push(st.within_limit_pct + '% on time');
      bits.push(st.finished + ' done');
      row.appendChild(el('div', 'dai-row-sub', bits.join(' · ')));
      if (st.limit_days) {
        var meter = el('div', 'dai-meter is-' + status);
        var bar = el('i');
        bar.style.width = Math.min(100, Math.round((100 * st.median_days) / (st.limit_days * 2))) + '%';
        meter.appendChild(bar);
        row.appendChild(meter);
      }
      box.appendChild(row);
    });
    return box;
  }

  function cardsFor(tools) {
    var out = [];
    (tools || []).forEach(function (t) {
      var d = t.data || {};
      if (!t.ok) return;
      if (d.kpis) out.push(kpiCard(d));
      if (d.stages && d.stages.length) out.push(stagesCard(d));
      if (d.loan) out.push(loanCard(d.loan));
      if (d.items && d.items.length) {
        var box = el('div', 'dai-cards');
        d.items.forEach(function (it) {
          box.appendChild(rowCard(it));
        });
        var foot = moreFooter(d, d.items.length);
        if (foot) box.appendChild(foot);
        out.push(box);
      }
      var links = d.links || {};
      if (links.excel_export_url && safeHref(links.excel_export_url)) {
        var lb = el('div', 'dai-cards');
        var row = el('a', 'dai-row');
        row.href = safeHref(links.excel_export_url);
        row.appendChild(el('div', 'dai-row-title', 'Download Excel'));
        row.appendChild(el('div', 'dai-row-sub', 'Pipeline report for your scope'));
        lb.appendChild(row);
        out.push(lb);
      }
    });
    return out;
  }

  ready(function () {
    var root = document.getElementById('decsi-agent-widget');
    if (!root) return;

    var apiUrl = root.getAttribute('data-api-url') || '';
    var historyTpl = root.getAttribute('data-history-url-tpl') || '';
    var csrf = csrfToken(root.getAttribute('data-csrf') || '');
    var storageKey = 'decsi_agent_convo_v2';

    var launcher = root.querySelector('.dai-launcher');
    var closeBtn = root.querySelector('[data-agent-close]');
    var newBtn = root.querySelector('[data-agent-new]');
    var expandBtn = root.querySelector('[data-agent-expand]');
    var scroller = root.querySelector('.dai-scroll');
    var welcome = root.querySelector('[data-agent-welcome]');
    var log = root.querySelector('.dai-log');
    var form = root.querySelector('.dai-composer');
    var input = form && form.querySelector('textarea');
    var sendBtn = root.querySelector('.dai-send');
    var statusEl = root.querySelector('.decsi-agent-status');
    var typing = root.querySelector('.dai-typing');
    var confirmBox = root.querySelector('#decsi-agent-confirm');
    var storyBox = document.getElementById('decsi-agent-story');
    var storyBody = document.getElementById('decsi-agent-story-body');
    var storyStatus = document.getElementById('decsi-agent-story-status');

    var convoId = '';
    var historyLoaded = false;
    var busy = false;
    try {
      convoId = sessionStorage.getItem(storageKey) || '';
      if (localStorage.getItem('decsi_agent_expanded') === '1') setExpanded(true);
    } catch (e) {}

    function setExpanded(on) {
      root.classList.toggle('is-expanded', !!on);
      if (expandBtn) expandBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
      try {
        localStorage.setItem('decsi_agent_expanded', on ? '1' : '0');
      } catch (e) {}
    }

    function forgetConversation() {
      try {
        sessionStorage.removeItem(storageKey);
      } catch (e) {}
      convoId = '';
      historyLoaded = false;
    }

    function openPanel() {
      root.classList.add('is-open');
      if (input) input.focus();
      if (convoId && !historyLoaded) loadHistory();
    }
    function closePanel() {
      root.classList.remove('is-open');
      if (launcher) launcher.focus();
    }
    function scrollDown() {
      if (scroller) scroller.scrollTop = scroller.scrollHeight;
    }
    var chips = root.querySelector('[data-agent-chips]');
    function showWelcome(on) {
      if (welcome) welcome.hidden = !on;
      if (chips) chips.hidden = !!on; // the welcome screen already shows the suggestions
    }

    function renderStory(story) {
      if (!storyBox || !storyBody) return;
      if (!story || (!story.applicant_name && !story.amount && story.status !== 'committed')) {
        storyBox.hidden = true;
        return;
      }
      storyBox.hidden = false;
      if (storyStatus) {
        var miss = (story.missing || []).join(', ');
        storyStatus.textContent = (story.status || 'draft') + (miss ? ' · needs ' + miss : '');
      }
      storyBody.textContent = story.summary || [
        'Applicant: ' + (story.applicant_name || '—'),
        'Amount: ' + (story.amount != null ? fmtMoney(story.amount) : '—'),
        'Purpose: ' + (story.reason || '—'),
      ].join('\n');
    }

    function appendMsg(role, content, tools, opts) {
      if (!log) return;
      opts = opts || {};
      showWelcome(false);
      var wrap = el('div', 'dai-msg dai-msg--' + role + (opts.error ? ' dai-msg--error' : ''));
      if (role === 'assistant' && tools && tools.length) {
        var trace = el('div', 'dai-trace');
        var seen = {};
        tools.forEach(function (t) {
          var label = TOOL_LABELS[t.tool] || 'Checked the hub';
          if (seen[label]) return;
          seen[label] = 1;
          var s = el('span', t.ok ? '' : 'is-fail');
          s.appendChild(icon(t.ok ? ICON_CHECK : ICON_X));
          s.appendChild(document.createTextNode(label));
          trace.appendChild(s);
        });
        wrap.appendChild(trace);
      }
      var bubble = el('div', 'dai-bubble');
      if (role === 'assistant') renderRich(bubble, content);
      else bubble.textContent = content || '';
      wrap.appendChild(bubble);
      if (role === 'assistant') {
        cardsFor(tools).forEach(function (c) {
          wrap.appendChild(c);
        });
        if (!opts.error && content) {
          var actions = el('div', 'dai-msg-actions');
          var copy = el('button');
          copy.type = 'button';
          copy.appendChild(icon(ICON_COPY));
          copy.appendChild(document.createTextNode('Copy'));
          copy.addEventListener('click', function () {
            var txt = bubble.innerText;
            if (navigator.clipboard) navigator.clipboard.writeText(txt).then(function () {
              copy.lastChild.textContent = 'Copied';
              setTimeout(function () { copy.lastChild.textContent = 'Copy'; }, 1400);
            });
          });
          actions.appendChild(copy);
          var hidden = opts.privacy && opts.privacy.masked && opts.privacy.hidden;
          var hiddenCount = 0;
          if (hidden) Object.keys(hidden).forEach(function (k) { hiddenCount += hidden[k] || 0; });
          if (hiddenCount) {
            var note = el('span', 'dai-privacy');
            note.title = 'Names, phone, ID and account numbers were replaced with placeholders before the question went to the AI model.';
            note.textContent = 'Personal data hidden from the AI: ' + hiddenCount;
            actions.appendChild(note);
          }
          wrap.appendChild(actions);
        }
      }
      log.appendChild(wrap);
      scrollDown();
    }

    function renderPending(p) {
      if (!confirmBox) return;
      if (!p || !p.summary) {
        confirmBox.hidden = true;
        return;
      }
      root.querySelector('#decsi-agent-confirm-summary').textContent = p.summary;
      root.querySelector('#decsi-agent-confirm-detail').textContent = p.detail || '';
      confirmBox.hidden = false;
      scrollDown();
      var primary = confirmBox.querySelector('.dai-btn--primary');
      if (primary) primary.focus();
    }

    function setBusy(on) {
      busy = !!on;
      if (input) input.disabled = busy;
      updateSend();
      if (typing) typing.classList.toggle('is-on', busy);
      if (busy) scrollDown();
    }
    function updateSend() {
      if (sendBtn) sendBtn.disabled = busy || !(input && input.value.trim());
    }
    function autoGrow() {
      if (!input) return;
      input.style.height = 'auto';
      input.style.height = Math.min(input.scrollHeight, 140) + 'px';
    }

    function loadHistory() {
      if (!convoId || !historyTpl) return;
      fetch(historyTpl.replace('{id}', encodeURIComponent(convoId)), { credentials: 'same-origin' })
        .then(function (res) { return res.json(); })
        .then(function (data) {
          if (!data || !data.ok) {
            forgetConversation();
            return;
          }
          historyLoaded = true;
          if (log) log.innerHTML = '';
          var msgs = data.messages || [];
          showWelcome(!msgs.length);
          msgs.forEach(function (m) {
            appendMsg(m.role, m.content, m.tools || []);
          });
          renderStory(data.story);
          renderPending(data.pending_action);
        })
        .catch(function () {});
    }

    function resetChat() {
      forgetConversation();
      if (log) log.innerHTML = '';
      showWelcome(true);
      renderStory(null);
      renderPending(null);
      if (statusEl) statusEl.textContent = '';
      if (input) {
        input.value = '';
        autoGrow();
        updateSend();
        input.focus();
      }
    }

    function sendMessage(text) {
      text = (text || '').trim();
      if (!text || busy || !apiUrl) return;
      if (/^\/?(clear|clear (cache|chat)|reset cache|new chat)$/i.test(text)) {
        resetChat();
        return;
      }
      if (confirmBox) confirmBox.hidden = true;
      appendMsg('user', text);
      if (input) {
        input.value = '';
        autoGrow();
      }
      setBusy(true);
      fetch(apiUrl, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
        body: JSON.stringify({ message: text, conversation_id: convoId || null }),
      })
        .then(function (res) {
          return res.json().then(function (data) { return { ok: res.ok, data: data }; });
        })
        .then(function (result) {
          var data = result.data || {};
          if (data.conversation_id) {
            convoId = String(data.conversation_id);
            historyLoaded = true;
            try {
              sessionStorage.setItem(storageKey, convoId);
            } catch (e) {}
          }
          var failed = !data.ok && !data.tools;
          appendMsg('assistant', data.reply || data.error || 'No reply.', data.tools || [], { error: failed && data.error === 'rate_limited', privacy: data.privacy });
          renderStory(data.story);
          renderPending(data.pending_action);
          if (statusEl) {
            statusEl.textContent = data.loan_request_code ? 'Linked loan: ' + data.loan_request_code : '';
          }
        })
        .catch(function () {
          appendMsg('assistant', 'Could not reach the assistant. Check your connection and try again.', [], { error: true });
        })
        .finally(function () {
          setBusy(false);
          if (input) input.focus();
        });
    }

    if (launcher) launcher.addEventListener('click', openPanel);
    if (closeBtn) closeBtn.addEventListener('click', closePanel);
    if (newBtn) newBtn.addEventListener('click', resetChat);
    if (expandBtn) {
      expandBtn.addEventListener('click', function () {
        setExpanded(!root.classList.contains('is-expanded'));
      });
    }
    root.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && root.classList.contains('is-open')) closePanel();
    });
    if (form) {
      form.addEventListener('submit', function (e) {
        e.preventDefault();
        sendMessage(input && input.value);
      });
    }
    if (input) {
      input.addEventListener('input', function () {
        autoGrow();
        updateSend();
      });
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          sendMessage(input.value);
        }
      });
    }
    root.querySelectorAll('[data-agent-chip]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        openPanel();
        sendMessage(btn.getAttribute('data-agent-chip') || btn.textContent);
      });
    });
    root.querySelectorAll('[data-agent-confirm]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        sendMessage(btn.getAttribute('data-agent-confirm'));
      });
    });

    showWelcome(true);

    try {
      var params = new URLSearchParams(window.location.search);
      if (params.get('agent') === '1' || root.getAttribute('data-auto-open') === '1' || window.__DECSI_AGENT_AUTO_OPEN) {
        openPanel();
      }
    } catch (e) {}
  });
})();

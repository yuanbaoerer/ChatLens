const MoectArchive = (() => {
  function mountHeader(name) {
    const title = document.getElementById('title');
    title.textContent = title.title = name;
    const panel = document.getElementById('header-panel');
    const header = panel.parentElement;
    const footer = document.getElementById('archive-pagination');
    const wide = matchMedia('(min-width: 1240px)');
    const row = document.createElement('div');
    row.className = 'header-toggle-row';
    row.innerHTML = `
      <span class="archive-brand" aria-hidden="true">
        <svg viewBox="0 0 28 28" fill="none">
          <rect width="28" height="28" rx="8" fill="currentColor"/>
          <path d="M8 6h12a3 3 0 0 1 3 3v4a3 3 0 0 1-3 3l.6 2-3.4-2H8a3 3 0 0 1-3-3V9a3 3 0 0 1 3-3Z" fill="var(--primary-foreground)" opacity=".52"/>
          <path d="M9 11h10a3 3 0 0 1 3 3v3a3 3 0 0 1-3 3h-7l-3.6 2 .6-2a3 3 0 0 1-3-3v-3a3 3 0 0 1 3-3Z" fill="var(--primary-foreground)"/>
          <path d="M10 14.5h7m-7 2.5h4" stroke="currentColor" stroke-linecap="round"/>
        </svg>Moect
      </span>
      <button id="toggle-header" type="button">
        <svg viewBox="0 0 20 20" aria-hidden="true" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
          <path class="fold-top" d="m5 12 5-5 5 5" stroke-width="1.8"/>
          <g class="fold-side" stroke-width="1.5"><rect x="2" y="3" width="16" height="14" rx="3"/><path d="M7.5 3v14m5.5-9-2 2 2 2"/></g>
        </svg>
      </button>`;
    const icon = paths => `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${paths}</svg>`;
    header.querySelector('.search').insertAdjacentHTML('beforeend', icon('<circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/>'));
    document.getElementById('print').insertAdjacentHTML('afterbegin', icon('<path d="M6 9V3h12v6M6 17H3V9h18v8h-3M6 14h12v7H6zM17 11.5h1"/>'));
    const toggle = row.querySelector('button');
    let topClosed = false, sideClosed = false, calendarOpen = false;
    panel.addEventListener('moect-calendar-modal', event => { calendarOpen = event.detail.open; });

    function sync() {
      const collapsed = wide.matches ? sideClosed : topClosed;
      const label = (collapsed ? '展开' : '收起') + (wide.matches ? '侧栏' : '顶栏');
      header.classList.toggle('is-collapsed', collapsed);
      panel.inert = collapsed;
      panel.setAttribute('aria-hidden', String(collapsed));
      footer.inert = wide.matches && collapsed;
      toggle.setAttribute('aria-expanded', String(!collapsed));
      toggle.setAttribute('aria-label', label);
      toggle.title = label;
    }

    function layout() {
      // A modal calendar must remain clickable even if this layout was folded earlier.
      if (calendarOpen) topClosed = sideClosed = false;
      document.documentElement.classList.toggle('has-sidebar', wide.matches);
      header.classList.remove('sidebar-motion');
      if (wide.matches) {
        header.prepend(row);
        header.append(footer);
      } else {
        header.append(row);
        if (footer.parentElement === header) document.body.append(footer);
      }
      toggle.setAttribute('aria-controls', wide.matches ? 'header-panel archive-pagination' : 'header-panel');
      sync();
    }

    toggle.addEventListener('click', () => {
      if (wide.matches) {
        header.classList.add('sidebar-motion');
        sideClosed = !sideClosed;
      } else topClosed = !topClosed;
      sync();
    });
    wide.addEventListener('change', layout);
    layout();
  }

  function metadata(description, time) {
    const meta = document.getElementById('meta');
    meta.textContent = description + (time ? ' · ' + time.replace('T', ' ') : '');
    const brand = document.createElement('span');
    brand.className = 'meta-brand';
    brand.textContent = ' · Moect';
    meta.append(brand);
  }

  function resourceSummary(target, summary) {
    target.textContent = '已保存 ' + (summary.available || 0) + ' 个资源';
    const labels = {skipped:'按设置跳过', missing:'缺失', encrypted:'未解密', unsupported:'不支持', corrupt:'校验失败'};
    for (const [key, label] of Object.entries(labels)) {
      const count = summary[key] || 0;
      const stat = document.createElement('span');
      if (!count) stat.className = 'stat-zero';
      stat.textContent = ' · ' + label + ' ' + count + (key === 'skipped' ? ' 项' : '');
      target.append(stat);
    }
  }

  function paginationModel(count, current, pageSize, group = null) {
    const pages = Math.ceil(Math.max(0, count) / pageSize);
    const last = Math.max(0, pages - 1);
    const selected = Math.max(0, Math.min(current, last));
    const start = 10 * Math.max(0, Math.min(Math.floor((group ?? selected) / 10), Math.floor(last / 10)));
    const numbers = Array.from({length: Math.min(10, Math.max(0, pages - start))}, (_, index) => start + index + 1);
    return {pages, selected, start, numbers, previousGroup: start > 0, nextGroup: start + 10 < pages};
  }

  function mountPager({pageSize, label, onPage}) {
    const footer = document.getElementById('archive-pagination');
    footer.innerHTML = `<div class="pagination-controls">
      <nav id="pagination">
        <button id="prev" type="button" aria-label="上一页">‹</button>
        <button id="prev-group" type="button" hidden>上一组</button>
        <span id="page-buttons"></span>
        <button id="next-group" type="button" hidden>下一组</button>
        <button id="next" type="button" aria-label="下一页">›</button>
      </nav>
      <div id="page-jump-controls" class="page-jump" role="group" aria-label="跳转到指定页" hidden>
        <label><span>跳至</span><input id="page-jump" type="number" min="1" inputmode="numeric" aria-label="跳转页码" aria-describedby="page-jump-error"><span>页</span></label>
        <button id="jump-go" type="button">跳转</button>
      </div>
    </div><div id="page" role="status"></div><div id="page-jump-error" role="status"></div>`;

    const byId = id => document.getElementById(id);
    const prev = byId('prev'), next = byId('next'), prevGroup = byId('prev-group'), nextGroup = byId('next-group');
    const pageButtons = byId('page-buttons'), jump = byId('page-jump'), jumpGo = byId('jump-go');
    const jumpControls = byId('page-jump-controls'), pageLabel = byId('page'), jumpError = byId('page-jump-error');
    byId('pagination').setAttribute('aria-label', label);
    if (typeof ResizeObserver === 'function') {
      new ResizeObserver(() => document.documentElement.style.setProperty('--archive-bottom-space', footer.offsetHeight + 16 + 'px')).observe(footer);
    }

    let count = 0, page = 0, group = 0, busy = false;
    function clearJumpError() {
      jumpError.textContent = '';
      jump.removeAttribute('aria-invalid');
    }
    function render(align) {
      const model = paginationModel(count, page, pageSize, align ? null : group);
      page = model.selected;
      group = model.start;
      footer.setAttribute('data-many', String(model.pages > 5));
      pageButtons.replaceChildren();
      for (const number of model.numbers) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = String(number);
        button.setAttribute('aria-label', '第 ' + number + ' 页');
        if (number === page + 1) button.setAttribute('aria-current', 'page');
        button.disabled = busy;
        button.onclick = () => onPage(number - 1);
        pageButtons.append(button);
      }
      jumpControls.hidden = model.pages < 20;
      jump.value = String(count ? page + 1 : 1);
      jump.max = String(Math.max(1, model.pages));
      jump.disabled = jumpGo.disabled = busy || !count;
      clearJumpError();
      pageLabel.textContent = '第 ' + (count ? page + 1 : 0) + ' / ' + model.pages + ' 页';
      prev.disabled = busy || page === 0;
      next.disabled = busy || page + 1 >= model.pages;
      prevGroup.hidden = nextGroup.hidden = model.pages <= 10;
      prevGroup.disabled = busy || !model.previousGroup;
      nextGroup.disabled = busy || !model.nextGroup;
    }
    prev.onclick = () => onPage(page - 1);
    next.onclick = () => onPage(page + 1);
    prevGroup.onclick = () => { group -= 10; render(false); };
    nextGroup.onclick = () => { group += 10; render(false); };
    jumpGo.onclick = () => {
      const requested = Number(jump.value);
      if (!Number.isInteger(requested) || requested < 1 || requested > Math.ceil(count / pageSize)) {
        jumpError.textContent = '请输入有效页码';
        jump.setAttribute('aria-invalid', 'true');
        jump.focus({preventScroll: true});
        return;
      }
      onPage(requested - 1);
    };
    jump.oninput = clearJumpError;
    jump.onkeydown = event => { if (event.key === 'Enter') jumpGo.click(); };

    return {
      update(nextCount, nextPage, reading = false, align = true) {
        count = nextCount;
        page = nextPage;
        busy = reading;
        render(align);
      },
    };
  }
  return {mountHeader, mountPager, paginationModel, metadata, resourceSummary};
})();

(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const ICONS = {
    folder: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M3.5 7.5A2 2 0 0 1 5.5 5.5h4l2 2.2h7a2 2 0 0 1 2 2v7.8a2 2 0 0 1-2 2H5.5a2 2 0 0 1-2-2z"/></svg>',
    folderOpen: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M3.5 8V7.3a2 2 0 0 1 2-2h3.8l2 2.2h7.2a2 2 0 0 1 2 2v1.2"/><path d="M4.2 10.7h16.2l-1.6 7.1a2 2 0 0 1-2 1.6H6.1a2 2 0 0 1-2-1.6z"/></svg>',
    image: '<svg viewBox="0 0 24 24" width="34" height="34" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><rect x="3.5" y="5" width="17" height="14" rx="2.5"/><circle cx="8.7" cy="9.6" r="1.4"/><path d="M4.5 17l4.8-4.5 3.2 3 2.7-2.6 4.3 4.1"/></svg>',
    camera: '<svg viewBox="0 0 24 24" width="34" height="34" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><path d="M4 8.5h3l1.4-2h7.2L17 8.5h3a1.5 1.5 0 0 1 1.5 1.5v8.5A1.5 1.5 0 0 1 20 20H4a1.5 1.5 0 0 1-1.5-1.5V10A1.5 1.5 0 0 1 4 8.5z"/><circle cx="12" cy="14" r="3.2"/></svg>',
  };

  const state = {
    server: null,
    roots: [],
    currentPath: '',
    currentParent: '',
    sort: 'mtime',
    order: 'desc',
    filter: 'all',
    recursive: false,
    q: '',
    items: [],
    total: 0,
    hasMore: false,
    truncated: false,
    loading: false,
    requestSeq: 0,
    navSeq: 0,
    settingsLibraries: [],
    settingsOpen: false,
    toastTimer: null,
    lightbox: {
      open: false,
      index: -1,
      scale: 1,
      tx: 0,
      ty: 0,
      dragging: false,
      dragStartX: 0,
      dragStartY: 0,
      infoOpen: false,
      infoSeq: 0,
      showSeq: 0,
      naturalW: 0,
      naturalH: 0,
      fullSeq: 0,
      fullLoading: false,
      fullLoaded: false,
      fullUrl: '',
      fullController: null,
    },
  };

  // ---------- 通用工具 ----------
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  async function api(path, options = {}) {
    const opts = { cache: 'no-store', ...options };
    opts.headers = { ...(options.headers || {}) };
    if (options.body && !opts.headers['Content-Type']) opts.headers['Content-Type'] = 'application/json';
    let res;
    try {
      res = await fetch(path, opts);
    } catch (err) {
      throw new Error('无法连接图片浏览器服务，请确认应用正在运行');
    }
    const ct = res.headers.get('content-type') || '';
    if (!res.ok) {
      let msg = `请求失败（HTTP ${res.status}）`;
      let errData = null;
      try {
        if (ct.includes('json')) {
          const data = await res.json();
          errData = data;
          if (data && data.error) msg = data.error;
        } else {
          const text = (await res.text()).trim();
          if (text) msg = text.slice(0, 200);
        }
      } catch (_) { /* ignore */ }
      const err = new Error(msg);
      err.status = res.status;
      err.data = errData;
      throw err;
    }
    if (ct.includes('json')) return res.json();
    return res.text();
  }

  function formatBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
    return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`;
  }

  function pad2(n) { return String(n).padStart(2, '0'); }

  function formatDate(ts, withTime = true) {
    if (!ts) return '';
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return '';
    const now = new Date();
    const date = `${d.getFullYear() === now.getFullYear() ? '' : d.getFullYear() + '-'}${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
    return withTime ? `${date} ${pad2(d.getHours())}:${pad2(d.getMinutes())}` : date;
  }

  function formatDateTimeText(text) {
    if (!text) return '';
    return String(text).replace(/^(\d{4}):(\d{2}):(\d{2})/, '$1-$2-$3');
  }

  function baseName(path) {
    const clean = String(path || '').replace(/\/+$/, '');
    if (!clean) return '/';
    if (clean === '/vol1/1000') return '我的文件';
    const parts = clean.split('/');
    return parts[parts.length - 1] || '/';
  }

  function isWithin(path, root) {
    if (!path || !root) return false;
    return path === root || path.startsWith(root.replace(/\/+$/, '') + '/');
  }

  function debounce(fn, delay = 260) {
    let timer = null;
    return (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), delay);
    };
  }

  function showToast(message, isError = false) {
    const node = $('toast');
    node.textContent = message;
    node.classList.toggle('error', !!isError);
    node.classList.remove('hidden');
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => node.classList.add('hidden'), 3200);
  }

  function setLoading(on) {
    state.loading = !!on;
    $('loadingBar').classList.toggle('hidden', !on);
  }

  // ---------- 初始化 ----------
  async function init() {
    bindEvents();
    try {
      const data = await api('api/state');
      applyServerState(data);
    } catch (err) {
      renderFatalError(err.message || '初始化失败');
      return;
    }
    const roots = state.roots;
    const saved = localStorage.getItem('pb_last_path') || '';
    const candidates = [];
    if (saved && roots.some(r => isWithin(saved, r.path))) candidates.push(saved);
    for (const r of roots) if (!candidates.includes(r.path)) candidates.push(r.path);
    if (!candidates.length) {
      renderNoRoots();
      return;
    }
    let ok = false;
    for (const p of candidates) {
      if (await navigate(p, { silent: true })) { ok = true; break; }
    }
    if (!ok) {
      state.currentPath = '';
      renderNoRoots('无法打开图库目录，可能是文件夹已被移动或权限被收回。');
    }
  }

  function applyServerState(data) {
    state.server = data;
    state.roots = Array.isArray(data.roots) ? data.roots : [];
    state.sort = data.default_sort || 'mtime';
    state.order = data.default_order || 'desc';
    $('sortSelect').value = state.sort;
    $('orderSelect').value = state.order;
    const caps = data.capabilities || {};
    const rawText = caps.raw && caps.raw.available ? caps.raw.decoder || 'LibRaw' : '未启用';
    $('brandSub').textContent = `飞牛 NAS · v${data.version || '1.0.0'}`;
    $('sideCapabilities').innerHTML = '';
    const lines = [
      ['普通图片', caps.pillow && caps.pillow.available ? `Pillow ${caps.pillow.version || ''}` : '组件缺失', !!(caps.pillow && caps.pillow.available)],
      ['HEIC / AVIF', caps.heif && caps.heif.available ? 'pillow-heif 已就绪' : '未启用', !!(caps.heif && caps.heif.available)],
      ['相机 RAW', caps.raw && caps.raw.available ? `${rawText} 已就绪` : '解码组件缺失', !!(caps.raw && caps.raw.available)],
    ];
    for (const [label, value, ok] of lines) {
      const row = el('div', 'cap-row');
      const dot = el('span', 'cap-dot' + (ok ? '' : ' bad'));
      const b = el('b', '', label);
      row.append(dot, b, el('span', '', `· ${value}`));
      $('sideCapabilities').appendChild(row);
    }
    renderRoots();
  }

  // ---------- 侧边栏 / 树 ----------
  function renderRoots() {
    const list = $('rootList');
    list.innerHTML = '';
    if (!state.roots.length) {
      const empty = el('div', 'dir-empty', '还没有可访问的图库目录');
      list.appendChild(empty);
      return;
    }
    for (const root of state.roots) {
      const btn = el('button', 'root-item');
      btn.type = 'button';
      btn.dataset.path = root.path;
      btn.title = root.path;
      if (state.currentPath && isWithin(state.currentPath, root.path)) btn.classList.add('active');
      const icon = el('span', 'root-icon');
      icon.innerHTML = ICONS.folderOpen;
      const meta = el('span', 'root-meta');
      meta.append(el('span', 'root-name', root.name || baseName(root.path)), el('span', 'root-path', root.path));
      const badgeText = root.type === 'system' ? '系统授权' : root.type === 'auto' ? '自动发现' : '图库';
      const badge = el('span', 'root-badge', badgeText);
      btn.append(icon, meta, badge);
      btn.addEventListener('click', () => { closeSidebar(); navigate(root.path); });
      list.appendChild(btn);
    }
  }

  function buildCrumbs(path) {
    if (!path) return [];
    const root = state.roots.find(r => isWithin(path, r.path));
    if (!root) {
      const segs = path.split('/').filter(Boolean);
      const out = [];
      let acc = '';
      for (let i = 0; i < segs.length; i++) {
        acc = i === 0 ? `/${segs[i]}` : `${acc}/${segs[i]}`;
        out.push({ name: segs[i] || '/', path: acc });
      }
      return out;
    }
    const out = [{ name: root.name || baseName(root.path), path: root.path }];
    const rel = path === root.path ? '' : path.slice(root.path.length).replace(/^\/+/, '');
    if (rel) {
      let acc = root.path;
      for (const seg of rel.split('/').filter(Boolean)) {
        acc += '/' + seg;
        out.push({ name: seg, path: acc });
      }
    }
    return out;
  }

  function renderBreadcrumb() {
    const nav = $('breadcrumb');
    nav.innerHTML = '';
    const crumbs = buildCrumbs(state.currentPath);
    if (!crumbs.length) {
      nav.appendChild(el('span', 'crumb current', '图库'));
      $('folderTitle').textContent = '图库';
      return;
    }
    crumbs.forEach((crumb, i) => {
      if (i > 0) nav.appendChild(el('span', 'crumb-sep', '/'));
      const btn = el('button', 'crumb' + (i === crumbs.length - 1 ? ' current' : ''), crumb.name);
      btn.type = 'button';
      btn.title = crumb.path;
      if (i < crumbs.length - 1) btn.addEventListener('click', () => navigate(crumb.path));
      nav.appendChild(btn);
    });
    $('folderTitle').textContent = crumbs[crumbs.length - 1].name;
  }

  function renderTree(data) {
    state.currentParent = data.parent || '';
    renderBreadcrumb();
    const list = $('dirList');
    list.innerHTML = '';
    if (state.currentParent) {
      const parentBtn = el('button', 'dir-item parent-item');
      parentBtn.type = 'button';
      const icon = el('span', 'dir-icon');
      icon.innerHTML = ICONS.folder;
      parentBtn.append(icon, el('span', 'dir-name', '← 上一级'));
      parentBtn.addEventListener('click', () => navigate(state.currentParent));
      list.appendChild(parentBtn);
    }
    const dirs = Array.isArray(data.dirs) ? data.dirs : [];
    for (const dir of dirs) {
      const btn = el('button', 'dir-item');
      btn.type = 'button';
      btn.title = dir.path;
      const icon = el('span', 'dir-icon');
      icon.innerHTML = ICONS.folder;
      btn.append(icon, el('span', 'dir-name', dir.name));
      btn.addEventListener('click', () => { closeSidebar(); navigate(dir.path); });
      list.appendChild(btn);
    }
    if (!dirs.length && !state.currentParent) {
      list.appendChild(el('div', 'dir-empty', '这个文件夹下没有子文件夹'));
    }
    if (!dirs.length && state.currentParent) {
      list.appendChild(el('div', 'dir-empty', '没有更多子文件夹'));
    }
    renderRoots();
  }

  // ---------- 图库列表 ----------
  function updateCount() {
    const label = $('itemCount');
    const n = state.total;
    if (state.q) label.textContent = `找到 ${n} 张`;
    else label.textContent = `${n} 张${state.filter === 'raw' ? ' RAW' : state.filter === 'image' ? ' 普通图片' : ''}`;
    if (state.truncated) label.textContent += '（已达上限）';
    const searchBox = $('activeSearch');
    searchBox.innerHTML = '';
    if (state.q) {
      searchBox.classList.remove('hidden');
      searchBox.append(el('span', '', '搜索关键词：'), el('b', '', state.q));
      const clear = el('button', 'mini-btn ghost', '清除搜索');
      clear.type = 'button';
      clear.addEventListener('click', () => { $('searchInput').value = ''; state.q = ''; loadGallery(true); });
      searchBox.appendChild(clear);
    } else {
      searchBox.classList.add('hidden');
    }
  }

  function placeholderSvg(item) {
    return item && item.kind === 'raw' ? ICONS.camera : ICONS.image;
  }

  function renderCards(items, offset) {
    const gallery = $('gallery');
    const frag = document.createDocumentFragment();
    items.forEach((item, i) => {
      const index = offset + i;
      const card = el('article', 'card');
      card.tabIndex = 0;
      card.dataset.index = String(index);
      card.title = item.name;

      const thumb = el('div', 'card-thumb');
      const ph = el('div', 'card-placeholder');
      ph.innerHTML = placeholderSvg(item);
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.decoding = 'async';
      img.alt = item.name;
      img.src = item.thumb;
      img.addEventListener('load', () => { img.classList.add('loaded'); ph.classList.add('hide'); });
      img.addEventListener('error', () => { img.style.display = 'none'; ph.classList.remove('hide'); });
      thumb.append(ph, img);

      const badges = el('div', 'card-badges');
      const extUpper = (item.ext || '').toUpperCase();
      if (item.kind === 'raw') {
        badges.appendChild(el('span', 'badge raw', `RAW · ${extUpper}`));
      } else if (['heic', 'heif', 'hif', 'avif'].includes((item.ext || '').toLowerCase())) {
        badges.appendChild(el('span', 'badge heif', extUpper));
      }
      if (item.kind !== 'raw') badges.appendChild(el('span', 'badge ext', extUpper));
      thumb.appendChild(badges);

      const body = el('div', 'card-body');
      body.appendChild(el('div', 'card-name', item.name));
      const sub = el('div', 'card-sub');
      sub.append(el('span', '', formatBytes(item.size)), el('span', '', formatDate(item.mtime)));
      body.appendChild(sub);
      card.append(thumb, body);
      const open = () => openLightbox(index);
      card.addEventListener('click', open);
      card.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); open(); }
      });
      frag.appendChild(card);
    });
    gallery.appendChild(frag);
  }

  async function copyText(text, okMessage) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
      }
      showToast(okMessage || '已复制');
    } catch (err) {
      showToast('复制失败，请手动选中命令复制', true);
    }
  }

  function appendCommandRow(container, command) {
    if (!command) return;
    const row = el('div', 'permission-cmd-row');
    const pre = el('pre', 'permission-cmd', command);
    const copy = el('button', 'mini-btn', '复制修复命令');
    copy.type = 'button';
    copy.addEventListener('click', () => copyText(command, '已复制修复命令'));
    row.append(pre, copy);
    container.appendChild(row);
  }

  function appendPermissionHelp(box, data) {
    if (!data || !data.fix_command) return;
    const wrap = el('div', 'permission-help');
    wrap.appendChild(el('div', 'permission-title', '这是飞牛文件夹权限问题，不是路径写错'));
    const who = data.app_user || 'picturebrowser';
    wrap.appendChild(el('p', 'permission-desc', `应用账号「${who}」对这个文件夹缺少读取/遍历权限。飞牛在系统设置里授权目录后，部分已有子文件夹可能没有继承到应用 ACL，所以需要单独补充授权：`));
    if (Array.isArray(data.steps) && data.steps.length) {
      const ol = el('ol', 'permission-steps');
      data.steps.forEach(step => ol.appendChild(el('li', '', step)));
      wrap.appendChild(ol);
    }
    appendCommandRow(wrap, data.fix_command);
    wrap.appendChild(el('p', 'permission-note', 'SSH 执行完命令后回到本页点「重试」即可。用文件管理器设置 ACL 时勾选「应用于此文件夹、全部子文件夹和文件」，以后新建文件夹也会自动继承。'));
    box.appendChild(wrap);
  }

  function renderEmpty(opts) {
    const box = $('emptyState');
    box.innerHTML = '';
    box.classList.remove('hidden');
    if (opts.icon) box.appendChild(el('div', 'empty-icon', opts.icon));
    box.appendChild(el('h3', '', opts.title || '没有图片'));
    if (opts.text) box.appendChild(el('p', '', opts.text));
    if (opts.actions && opts.actions.length) {
      const actions = el('div', 'empty-actions');
      for (const act of opts.actions) {
        const btn = el('button', act.primary ? 'primary-btn' : 'ghost-btn', act.label);
        btn.type = 'button';
        btn.addEventListener('click', act.onClick);
        actions.appendChild(btn);
      }
      box.appendChild(actions);
    }
    if (opts.tips) box.appendChild(el('div', 'empty-tips', opts.tips));
    if (typeof opts.extraBuilder === 'function') opts.extraBuilder(box);
  }

  function renderFolderAccessError(path, err) {
    state.items = [];
    state.total = 0;
    state.hasMore = false;
    updateCount();
    $('gallery').innerHTML = '';
    $('loadMoreBtn').classList.add('hidden');
    renderEmpty({
      icon: '🔒',
      title: '这个子文件夹应用没有读取权限',
      text: `无法打开：${path}`,
      actions: [
        { label: '返回', primary: true, onClick: () => navigate(state.currentPath, { silent: true }) },
        { label: '打开设置检查权限', onClick: () => openSettings() },
      ],
      extraBuilder: (box) => appendPermissionHelp(box, err && err.data),
    });
  }

  function renderNoRoots(message) {
    renderBreadcrumb();
    renderRoots();
    $('dirList').innerHTML = '';
    $('gallery').innerHTML = '';
    state.items = []; state.total = 0; state.hasMore = false;
    updateCount();
    $('loadMoreBtn').classList.add('hidden');
    const caps = (state.server && state.server.capabilities) || {};
    const formats = [];
    if (caps.pillow && caps.pillow.available) formats.push('JPG / PNG / WebP / GIF / BMP / TIFF / ICO / JPEG2000');
    if (caps.heif && caps.heif.available) formats.push('HEIC / HEIF / AVIF');
    if (caps.raw && caps.raw.available) formats.push('CR2 / CR3 / NEF / ARW / RAF / RW2 / ORF / PEF / DNG 等 RAW');
    renderEmpty({
      icon: '🖼️',
      title: message || '还没有可访问的图库目录',
      text: '请到飞牛「系统设置 → 应用 → 图片浏览器」给应用授权照片文件夹，然后回到本页点「刷新」或「重新检测」；也可以在设置里直接把 NAS 上的照片文件夹以绝对路径添加为图库。',
      actions: [
        { label: '添加图库目录', primary: true, onClick: () => openSettings(true) },
        { label: '重新检测', onClick: async () => {
          try {
            const data = await api('api/state');
            applyServerState(data);
            if (state.roots.length) { await navigate(state.roots[0].path, { silent: true }); showToast('已检测到可访问目录'); }
            else { renderNoRoots(); showToast('仍未检测到授权目录，可直接手动添加图库路径', true); }
          } catch (err) { showToast(`重新检测失败：${err.message || '未知错误'}`, true); }
        } },
      ],
      tips: `支持格式：${formats.join('；') || '常见图片格式'}。所有缩略图都在 NAS 本地生成，不会上传到外部网络。`,
    });
  }

  function renderFatalError(message) {
    state.roots = [];
    renderEmpty({
      icon: '⚠️',
      title: '图片浏览器暂时无法连接',
      text: message || '请确认应用已经启动，然后刷新页面重试。',
      actions: [{ label: '刷新重试', primary: true, onClick: () => window.location.reload() }],
      tips: '如果持续失败，请查看飞牛应用中心里的运行日志。',
    });
    $('gallery').innerHTML = '';
    $('loadMoreBtn').classList.add('hidden');
  }

  async function navigate(path, opts = {}) {
    if (!path) return false;
    const seq = ++state.navSeq;
    state.requestSeq++;
    state.q = '';
    $('searchInput').value = '';
    updateCount();
    setLoading(true);
    try {
      const tree = await api('api/tree?path=' + encodeURIComponent(path));
      if (seq !== state.navSeq) return false;
      state.currentPath = tree.path || path;
      renderTree(tree);
      localStorage.setItem('pb_last_path', state.currentPath);
      closeSidebar();
      return await loadGallery(true, seq);
    } catch (err) {
      if (seq !== state.navSeq) return false;
      if (!opts.silent) {
        showToast(err.message || '打开文件夹失败', true);
        if (err && err.data && err.data.fix_command && state.currentPath) {
          renderFolderAccessError(path, err);
        } else if (!state.currentPath) {
          renderNoRoots(err.message || '无法打开该文件夹');
        }
      }
      setLoading(false);
      return false;
    }
  }

  async function loadGallery(reset, navToken = state.navSeq) {
    if (!state.currentPath) return false;
    const seq = ++state.requestSeq;
    if (reset) {
      state.items = [];
      state.total = 0;
      state.hasMore = false;
      state.truncated = false;
      $('gallery').innerHTML = '';
      $('emptyState').classList.add('hidden');
      $('loadMoreBtn').classList.add('hidden');
    }
    setLoading(true);
    const params = new URLSearchParams({
      path: state.currentPath,
      offset: String(reset ? 0 : state.items.length),
      limit: '120',
      sort: state.sort,
      order: state.order,
      filter: state.filter,
      recursive: state.recursive ? '1' : '0',
    });
    if (state.q) params.set('q', state.q);
    try {
      const data = await api('api/list?' + params.toString());
      if (seq !== state.requestSeq || navToken !== state.navSeq) return false;
      const offset = state.items.length;
      const newItems = Array.isArray(data.items) ? data.items : [];
      renderCards(newItems, offset);
      state.items.push(...newItems);
      state.total = Number(data.total) || 0;
      state.hasMore = !!data.has_more;
      state.truncated = !!data.truncated;
      updateCount();
      $('loadMoreBtn').classList.toggle('hidden', !state.hasMore);
      if (state.total === 0) {
        if (state.q) {
          renderEmpty({
            icon: '🔎',
            title: `没有找到匹配「${state.q}」的图片`,
            text: '试试更短的关键词，或清除搜索查看当前文件夹的全部图片。',
            actions: [{ label: '清除搜索', onClick: () => { $('searchInput').value = ''; state.q = ''; loadGallery(true); } }],
          });
        } else if (state.filter !== 'all') {
          renderEmpty({
            icon: state.filter === 'raw' ? '📷' : '🖼️',
            title: state.filter === 'raw' ? '这个文件夹里没有 RAW 文件' : '这个文件夹里没有普通图片',
            text: '可以切换类型筛选查看全部图片。',
            actions: [{ label: '查看全部', primary: true, onClick: () => setFilter('all') }],
          });
        } else {
          const caps = (state.server && state.server.capabilities) || {};
          const rawFormats = caps.raw && caps.raw.formats ? caps.raw.formats.join(' / ') : 'CR3 / NEF / ARW / RAF / DNG 等';
          renderEmpty({
            icon: '📂',
            title: '这个文件夹里没有找到图片',
            text: state.recursive ? '连同子文件夹也没有找到支持的图片文件。' : '如果照片在子文件夹里，可以勾选上方的「含子文件夹」，或者从左侧进入子文件夹浏览。',
            actions: [
              { label: '刷新', primary: true, onClick: () => loadGallery(true) },
              ...(state.currentParent ? [{ label: '返回上一级', onClick: () => navigate(state.currentParent) }] : []),
            ],
            tips: `支持 JPG / PNG / WebP / GIF / BMP / TIFF / HEIC / HEIF / AVIF 等主流格式，以及 ${rawFormats} 等主流相机 RAW。`,
          });
        }
      }
      return true;
    } catch (err) {
      if (seq !== state.requestSeq || navToken !== state.navSeq) return false;
      if (reset) {
        $('gallery').innerHTML = '';
        state.items = [];
        state.total = 0;
        updateCount();
        renderEmpty({
          icon: '⚠️',
          title: '读取文件夹失败',
          text: err.message || '应用可能没有该文件夹的读取权限。',
          actions: [
            { label: '重试', primary: true, onClick: () => loadGallery(true) },
            { label: '添加 / 检查图库目录', onClick: () => openSettings(true) },
          ],
          extraBuilder: (box) => appendPermissionHelp(box, err && err.data),
        });
      } else {
        showToast(err.message || '加载更多失败', true);
      }
      return false;
    } finally {
      if (seq === state.requestSeq) setLoading(false);
    }
  }

  function setFilter(filter) {
    if (state.filter === filter) return;
    state.filter = filter;
    document.querySelectorAll('#kindFilter button').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.filter === filter);
    });
    loadGallery(true);
  }

  // ---------- 全屏查看器 ----------
  function currentItem() {
    return state.items[state.lightbox.index] || null;
  }

  function openLightbox(index) {
    if (index < 0 || index >= state.items.length) return;
    state.lightbox.open = true;
    state.lightbox.index = index;
    $('lightbox').classList.remove('hidden');
    document.body.style.overflow = 'hidden';
    showLightboxItem();
  }

  function closeLightbox() {
    state.lightbox.open = false;
    state.lightbox.index = -1;
    state.lightbox.showSeq++;
    state.lightbox.infoSeq++;
    releaseFullRender();
    $('lightbox').classList.add('hidden');
    $('lbImage').removeAttribute('src');
    $('lbImage').classList.remove('ready');
    $('lbImage').dataset.full = '';
    $('lbImage').dataset.fallback = '';
    $('lbError').classList.add('hidden');
    $('lbSpinner').classList.add('hidden');
    document.body.style.overflow = '';
    // 释放当前图片，避免大图占用内存
    $('lbImage').style.transform = '';
    resetStageGesture();
  }

  // 浏览器可直接解码的原图格式：查看器直接加载原始文件，不做二次压缩/缩放。
  const DIRECT_VIEW_EXTS = new Set(['jpg', 'jpeg', 'jpe', 'jfif', 'png', 'webp', 'gif', 'bmp', 'dib', 'ico', 'avif']);

  function isDirectView(item) {
    if (!item) return false;
    return typeof item.direct_view === 'boolean' ? item.direct_view : DIRECT_VIEW_EXTS.has(item.ext);
  }

  function viewerSource(item, preferOriginal = true) {
    return preferOriginal && isDirectView(item) ? item.original : item.preview;
  }

  function renderSource(item) {
    if (!item) return '';
    if (item.render) return item.render;
    return 'api/render?path=' + encodeURIComponent(item.path);
  }

  function isCompactView() {
    return window.matchMedia('(max-width: 900px), (max-width: 1100px) and (pointer: coarse)').matches;
  }

  // 触屏手势状态（单指拖动/滑动切换、双指缩放、双击放大）
  const stagePointers = new Map();
  let stageGesture = null;
  let lastTouchTs = 0;
  let lastTapTs = 0;
  let lastTapX = 0;
  let lastTapY = 0;

  function resetStageGesture() {
    stagePointers.clear();
    stageGesture = null;
    const lb = state.lightbox;
    lb.dragging = false;
    const stage = $('lbStage');
    if (stage) stage.classList.remove('dragging');
  }

  function releaseFullRender() {
    const lb = state.lightbox;
    lb.fullSeq++;
    lb.fullLoading = false;
    lb.fullLoaded = false;
    if (lb.fullController) {
      try { lb.fullController.abort(); } catch (_) { /* ignore */ }
      lb.fullController = null;
    }
    if (lb.fullUrl) {
      try { URL.revokeObjectURL(lb.fullUrl); } catch (_) { /* ignore */ }
      lb.fullUrl = '';
    }
  }

  function setRenderButtonState(mode) {
    const btn = $('lbOriginalBtn');
    const label = btn.querySelector('span');
    btn.classList.remove('hidden', 'loading', 'active');
    btn.disabled = false;
    if (mode === 'hidden') {
      btn.classList.add('hidden');
      return;
    }
    if (mode === 'loading') {
      btn.classList.add('loading');
      btn.disabled = true;
      label.textContent = '加载原图…';
      btn.title = '正在生成全分辨率原图，请稍候…';
    } else if (mode === 'loaded') {
      btn.classList.add('active');
      label.textContent = '原图已显示';
      btn.title = '当前已显示全分辨率原图';
    } else if (mode === 'error') {
      label.textContent = '重试原图';
      btn.title = '上次加载失败，点击重试全分辨率原图';
    } else {
      label.textContent = '查看原图';
      btn.title = '在当前页面加载全分辨率原图（不会下载原文件）';
    }
  }

  function downloadOriginal(item) {
    if (!item) return;
    const a = document.createElement('a');
    a.href = item.original + (item.original.includes('?') ? '&' : '?') + 'download=1';
    a.download = item.name;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  // 拉取服务端生成的全分辨率 JPEG，在当前查看器内替换预览图（不会触发下载，也不依赖浏览器解码 RAW/HEIC/TIFF）。
  async function loadFullRender(item, seq) {
    const lb = state.lightbox;
    if (!item || !lb.open || seq !== lb.showSeq || currentItem() !== item) return;
    if (lb.fullLoaded) {
      setRenderButtonState('loaded');
      return;
    }
    if (lb.fullLoading) return;
    lb.fullLoading = true;
    const fullToken = ++lb.fullSeq;
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    lb.fullController = controller;
    setRenderButtonState('loading');
    try {
      const res = await fetch(renderSource(item), controller ? { signal: controller.signal, cache: 'no-store' } : { cache: 'no-store' });
      if (!res.ok) {
        const ct = res.headers.get('content-type') || '';
        let msg = `HTTP ${res.status}`;
        try {
          if (ct.includes('json')) {
            const data = await res.json();
            if (data && data.error) msg = data.error;
          } else {
            const text = (await res.text()).trim();
            if (text) msg = text.slice(0, 200);
          }
        } catch (_) { /* ignore */ }
        throw new Error(msg);
      }
      const blob = await res.blob();
      if (fullToken !== lb.fullSeq || seq !== lb.showSeq || currentItem() !== item || !lb.open) return;
      const objUrl = URL.createObjectURL(blob);
      const pre = new Image();
      await new Promise((resolve, reject) => {
        pre.onload = () => resolve();
        pre.onerror = () => reject(new Error('全分辨率图片解码失败'));
        pre.src = objUrl;
      });
      if (fullToken !== lb.fullSeq || seq !== lb.showSeq || currentItem() !== item || !lb.open) {
        try { URL.revokeObjectURL(objUrl); } catch (_) { /* ignore */ }
        return;
      }
      const oldUrl = lb.fullUrl;
      lb.fullUrl = objUrl;
      lb.fullLoaded = true;
      lb.fullLoading = false;
      lb.fullController = null;
      const img = $('lbImage');
      img.dataset.full = '1';
      img.dataset.fallback = '';
      img.classList.add('ready');
      $('lbError').classList.add('hidden');
      $('lbFallbackBtn').classList.add('hidden');
      $('lbSpinner').classList.add('hidden');
      lb.naturalW = pre.naturalWidth;
      lb.naturalH = pre.naturalHeight;
      img.src = objUrl;
      if (oldUrl) {
        try { URL.revokeObjectURL(oldUrl); } catch (_) { /* ignore */ }
      }
      setRenderButtonState('loaded');
    } catch (err) {
      if (fullToken !== lb.fullSeq || seq !== lb.showSeq || currentItem() !== item) return;
      if (err && err.name === 'AbortError') return;
      lb.fullLoading = false;
      lb.fullController = null;
      setRenderButtonState('error');
      showToast(`全分辨率原图加载失败：${(err && err.message) || '未知错误'}`, true);
      if (!$('lbError').classList.contains('hidden')) $('lbFallbackBtn').classList.remove('hidden');
    }
  }

  function resetZoom() {
    state.lightbox.scale = 1;
    state.lightbox.tx = 0;
    state.lightbox.ty = 0;
    applyZoom();
  }

  function setZoom(value) {
    const lb = state.lightbox;
    lb.scale = Math.max(1, Math.min(8, value));
    if (lb.scale <= 1.001) {
      lb.scale = 1;
      lb.tx = 0;
      lb.ty = 0;
    }
    applyZoom();
  }

  function applyZoom() {
    const lb = state.lightbox;
    const img = $('lbImage');
    img.style.transform = `translate(${lb.tx}px, ${lb.ty}px) scale(${lb.scale})`;
    $('zoomLabel').textContent = `${Math.round(lb.scale * 100)}%`;
    $('lbStage').classList.toggle('can-pan', lb.scale > 1.001);
  }

  function showLightboxItem() {
    const item = currentItem();
    if (!item) return;
    const lb = state.lightbox;
    releaseFullRender();
    const seq = ++lb.showSeq;
    lb.infoSeq++;
    $('lbName').textContent = item.name;
    updateLightboxIndex();
    $('lbPrev').disabled = lb.index <= 0;
    $('lbNext').disabled = lb.index >= state.items.length - 1 && !state.hasMore;
    resetZoom();
    $('lbError').classList.add('hidden');
    $('lbFallbackBtn').classList.add('hidden');
    const img = $('lbImage');
    img.classList.remove('ready');
    img.removeAttribute('src');
    img.dataset.fallback = '';
    img.dataset.full = '';
    $('lbSpinner').classList.remove('hidden');

    // 浏览器可直接解码的格式（JPG/PNG/WebP 等）直接显示原图；RAW/HEIC/TIFF 等先显示预览，再自动升级为全分辨率渲染。
    const direct = isDirectView(item);
    setRenderButtonState(direct ? 'hidden' : 'preview');
    $('lbFallbackBtn').textContent = direct ? '下载原文件' : '重试加载全分辨率原图';
    img.onload = () => {
      if (seq !== lb.showSeq) return;
      $('lbSpinner').classList.add('hidden');
      img.classList.add('ready');
      lb.naturalW = img.naturalWidth;
      lb.naturalH = img.naturalHeight;
      if (img.dataset.full === '1') {
        setRenderButtonState('loaded');
        return;
      }
      const originalFailed = direct && img.dataset.fallback === '1';
      if (direct && !originalFailed) return;
      // 非直读格式，或直读原图在此 WebView 中无法解码：显示「查看原图」并自动加载全分辨率渲染。
      setRenderButtonState('preview');
      $('lbFallbackBtn').textContent = '重试加载全分辨率原图';
      if (!(navigator.connection && navigator.connection.saveData)) loadFullRender(item, seq);
    };
    img.onerror = () => {
      if (seq !== lb.showSeq || img.dataset.full === '1') return;
      if (direct && img.dataset.fallback !== '1') {
        // 原图因体积过大或编码异常加载失败时，自动退回高质量预览，并改由服务端渲染原图。
        img.dataset.fallback = '1';
        img.src = item.preview;
        return;
      }
      $('lbSpinner').classList.add('hidden');
      img.classList.remove('ready');
      $('lbErrorText').textContent = item.kind === 'raw'
        ? 'RAW 预览生成失败，可能文件已损坏，或当前设备内存不足。可尝试重新加载全分辨率原图。'
        : '文件可能已损坏、格式不受支持，或应用没有读取权限。';
      $('lbError').classList.remove('hidden');
      $('lbFallbackBtn').classList.remove('hidden');
      if (!direct) setRenderButtonState('error');
    };
    img.src = viewerSource(item, direct);

    if (lb.infoOpen) loadLightboxInfo(item);
    preloadNeighbors(lb.index);
  }

  function updateLightboxIndex() {
    const lb = state.lightbox;
    if (lb.index < 0) return;
    const more = state.hasMore ? '+' : '';
    $('lbIndex').textContent = `${lb.index + 1} / ${state.items.length}${more}`;
  }

  function preloadNeighbors(index) {
    // 手机/平板上的原图往往很大，不预加载相邻图片，节省流量和内存
    if (isCompactView() || (navigator.connection && navigator.connection.saveData)) return;
    for (const delta of [-1, 1]) {
      const item = state.items[index + delta];
      if (!item) continue;
      const img = new Image();
      img.src = viewerSource(item);
    }
  }

  async function goPrev() {
    const lb = state.lightbox;
    if (!lb.open || lb.index <= 0) return;
    lb.index--;
    showLightboxItem();
  }

  async function goNext() {
    const lb = state.lightbox;
    if (!lb.open) return;
    if (lb.index + 1 < state.items.length) {
      lb.index++;
      showLightboxItem();
      return;
    }
    if (state.hasMore && !state.loading) {
      await loadGallery(false);
      if (lb.index + 1 < state.items.length) {
        lb.index++;
        showLightboxItem();
      }
    }
  }

  function toggleLightboxInfo() {
    const lb = state.lightbox;
    lb.infoOpen = !lb.infoOpen;
    $('lbInfo').classList.toggle('hidden', !lb.infoOpen);
    $('lbInfoBtn').classList.toggle('active', lb.infoOpen);
    const item = currentItem();
    if (item && lb.infoOpen) loadLightboxInfo(item);
    else lb.infoSeq++;
  }

  function infoRow(key, value, mono = false) {
    const row = el('div', 'info-row');
    row.append(el('span', 'k', key));
    const v = el('span', 'v' + (mono ? ' mono' : ''), value === 0 || value ? String(value) : '—');
    row.appendChild(v);
    return row;
  }

  function infoBlock(title, rows) {
    const block = el('div', 'info-block');
    block.appendChild(el('h4', '', title));
    for (const [k, v, mono] of rows) block.appendChild(infoRow(k, v, !!mono));
    return block;
  }

  async function loadLightboxInfo(item) {
    const lb = state.lightbox;
    const seq = ++lb.infoSeq;
    const body = $('lbInfoBody');
    body.innerHTML = '';
    body.appendChild(el('div', 'info-loading', '正在读取图片信息…'));
    try {
      const meta = await api('api/info?path=' + encodeURIComponent(item.path));
      if (seq !== lb.infoSeq || currentItem() !== item) return;
      body.innerHTML = '';
      const fileRows = [
        ['文件名', meta.name],
        ['格式', meta.format_label || meta.format || item.ext.toUpperCase()],
        ['分辨率', meta.width && meta.height ? `${meta.width} × ${meta.height}` : '—'],
        ['像素', meta.megapixels ? `${meta.megapixels} MP` : '—'],
        ['大小', formatBytes(meta.size)],
        ['修改时间', formatDate(meta.mtime)],
      ];
      body.appendChild(infoBlock('文件', fileRows));
      const shotRows = [
        ['相机', meta.camera],
        ['镜头', meta.lens],
        ['光圈', meta.aperture],
        ['快门', meta.shutter],
        ['ISO', meta.iso],
        ['焦距', meta.focal],
        ['拍摄时间', formatDateTimeText(meta.taken_at)],
      ].filter(r => r[1]);
      if (shotRows.length) body.appendChild(infoBlock('拍摄信息', shotRows));
      body.appendChild(infoBlock('位置', [
        ['所在目录', item.path.slice(0, Math.max(0, item.path.lastIndexOf('/'))) || '/', true],
      ]));
      const tags = el('div', 'info-tags');
      tags.append(el('span', 'info-tag', meta.raw ? 'RAW 原片' : '标准图片'));
      if (meta.decoder) tags.append(el('span', 'info-tag', meta.decoder));
      if (meta.embedded_thumb_width) tags.append(el('span', 'info-tag', `内嵌预览 ${meta.embedded_thumb_width}px`));
      if (meta.animated) tags.append(el('span', 'info-tag', item.ext === 'gif' ? 'GIF 动图' : '可能为动态图'));
      body.appendChild(tags);
    } catch (err) {
      if (seq !== lb.infoSeq || currentItem() !== item) return;
      body.innerHTML = '';
      body.appendChild(el('div', 'info-loading', `读取信息失败：${err.message || '未知错误'}`));
    }
  }

  // ---------- 设置 ----------
  function openSettings(focusInput = false) {
    if (!state.server) return;
    state.settingsLibraries = [...(state.server.libraries || [])];
    state.settingsOpen = true;
    $('settingsModal').classList.remove('hidden');
    $('settingsError').classList.add('hidden');
    $('permCheckResult').classList.add('hidden');
    $('permCheckResult').innerHTML = '';
    $('newLibraryPath').value = '';
    $('prefSort').value = state.server.default_sort || 'mtime';
    $('prefOrder').value = state.server.default_order || 'desc';
    renderSettings();
    if (focusInput) setTimeout(() => $('newLibraryPath').focus(), 60);
  }

  function closeSettings() {
    state.settingsOpen = false;
    $('settingsModal').classList.add('hidden');
    $('settingsError').classList.add('hidden');
  }

  function showSettingsError(message) {
    const box = $('settingsError');
    box.textContent = message || '';
    box.classList.toggle('hidden', !message);
  }

  function renderSettings() {
    const sysBox = $('systemDirs');
    sysBox.innerHTML = '';
    const systemDirs = state.roots.filter(r => r.type === 'system' || r.type === 'auto');
    if (!systemDirs.length) {
      sysBox.appendChild(el('div', 'path-empty', '暂未检测到飞牛系统授权目录。可点右上角「重新检测授权」；如果仍为空，请在下方直接填写 NAS 照片文件夹的绝对路径添加为图库。'));
    } else {
      for (const dir of systemDirs) {
        const row = el('div', 'path-row');
        const icon = el('span', 'path-icon'); icon.innerHTML = ICONS.folder;
        const main = el('div', 'p-main');
        main.append(el('div', 'p-path', dir.path), el('div', 'p-kind', dir.type === 'auto' ? '自动发现的可读目录' : '飞牛系统授权（只读）'));
        row.append(icon, main);
        row.querySelector('.p-path').title = dir.path;
        sysBox.appendChild(row);
      }
    }

    const libBox = $('libraryDirs');
    libBox.innerHTML = '';
    if (!state.settingsLibraries.length) {
      libBox.appendChild(el('div', 'path-empty', '还没有添加自定义图库目录'));
    } else {
      state.settingsLibraries.forEach((path, i) => {
        const row = el('div', 'path-row');
        const icon = el('span', 'path-icon'); icon.innerHTML = ICONS.folder;
        const main = el('div', 'p-main');
        const p = el('div', 'p-path', path); p.title = path;
        main.append(p, el('div', 'p-kind', '自定义图库'));
        const rm = el('button', 'p-remove', '移除');
        rm.type = 'button';
        rm.addEventListener('click', () => {
          state.settingsLibraries.splice(i, 1);
          renderSettings();
        });
        row.append(icon, main, rm);
        libBox.appendChild(row);
      });
    }

    const caps = (state.server && state.server.capabilities) || {};
    const capBox = $('capabilityList');
    capBox.innerHTML = '';
    const capRows = [];
    if (caps.pillow && caps.pillow.available) {
      capRows.push([true, `普通图片解码：Pillow ${caps.pillow.version || ''}`, 'JPG / PNG / WebP / GIF / BMP / TIFF / ICO / JPEG2000 等']);
    } else {
      capRows.push([false, '普通图片解码组件缺失', caps.pillow && caps.pillow.error || '']);
    }
    if (caps.heif && caps.heif.available) {
      capRows.push([true, `HEIC / HEIF / AVIF：pillow-heif ${caps.heif.version || ''}`, '支持 iPhone / 相机 HEIC 与 AVIF']);
    } else {
      capRows.push([false, 'HEIC / AVIF 支持未启用', caps.heif && caps.heif.error || '']);
    }
    if (caps.raw && caps.raw.available) {
      capRows.push([true, `相机 RAW：${caps.raw.decoder || 'LibRaw'}`, 'CR2 / CR3 / NEF / NRW / ARW / RAF / RW2 / ORF / PEF / DNG / SRW 等']);
    } else {
      capRows.push([false, '相机 RAW 解码组件缺失', '请重新安装完整安装包']);
    }
    for (const [ok, title, desc] of capRows) {
      const row = el('div', 'cap-row');
      row.append(el('span', 'cap-dot' + (ok ? '' : ' bad')), el('b', '', title), el('span', '', `· ${desc}`));
      capBox.appendChild(row);
    }
    $('cacheStatus').textContent = '缩略图、预览和全分辨率原图自动缓存，超过 2GB 时会自动清理较旧文件。';
  }

  function addLibraryFromInput() {
    const input = $('newLibraryPath');
    const value = input.value.trim();
    if (!value) { showSettingsError('请填写文件夹的绝对路径'); input.focus(); return; }
    if (!value.startsWith('/')) { showSettingsError('请填写以 / 开头的绝对路径，例如 /vol1/1000/Photos'); input.focus(); return; }
    if (value.split('/').includes('..')) { showSettingsError('路径里不能包含 ..'); input.focus(); return; }
    const normalized = value.replace(/\/+$/, '') || '/';
    if (state.settingsLibraries.includes(normalized)) {
      showSettingsError('这个目录已经在图库列表里了');
      return;
    }
    state.settingsLibraries.push(normalized);
    input.value = '';
    showSettingsError('');
    renderSettings();
    input.focus();
  }

  async function checkPermissions() {
    const btn = $('checkPermsBtn');
    const box = $('permCheckResult');
    btn.disabled = true;
    btn.textContent = '检查中…';
    box.classList.remove('hidden');
    box.innerHTML = '';
    box.appendChild(el('div', 'perm-checking', '正在扫描图库和子文件夹权限…'));
    try {
      const data = await api('api/access/check', { method: 'POST' });
      box.innerHTML = '';
      const issues = Array.isArray(data.issues) ? data.issues : [];
      const suffix = data.truncated ? '（目录较多，仅检查了前一部分）' : '';
      if (!issues.length) {
        box.appendChild(el('div', 'perm-ok', `已检查 ${data.checked || 0} 个文件夹，应用账号「${data.app_user || 'picturebrowser'}」都能正常读取。${suffix}`));
        return;
      }
      box.appendChild(el('div', 'perm-bad', `发现 ${issues.length} 个文件夹应用账号「${data.app_user || 'picturebrowser'}」无法读取：`));
      const ul = el('ul', 'perm-issue-list');
      issues.slice(0, 20).forEach(it => {
        const li = el('li', '');
        li.append(el('code', '', it.path), el('span', 'perm-reason', ` · ${it.reason || '没有读取权限'}`));
        ul.appendChild(li);
      });
      if (issues.length > 20) ul.appendChild(el('li', '', `……以及另外 ${issues.length - 20} 个`));
      box.appendChild(ul);
      box.appendChild(el('div', 'section-help', '原因：飞牛系统授权目录后，部分已有子文件夹没有继承到应用 ACL（系统设置里仍显示已授权，但应用账号实际读不到）。可按下面任一方式修复：'));
      if (Array.isArray(data.steps) && data.steps.length) {
        const ol = el('ol', 'permission-steps');
        data.steps.forEach(step => ol.appendChild(el('li', '', step)));
        box.appendChild(ol);
      }
      appendCommandRow(box, data.fix_command);
      if (data.truncated) box.appendChild(el('div', 'section-help', suffix));
    } catch (err) {
      box.innerHTML = '';
      box.appendChild(el('div', 'perm-bad', `检查失败：${err.message || '未知错误'}`));
    } finally {
      btn.disabled = false;
      btn.textContent = '检查目录权限';
    }
  }

  async function refreshAuth() {
    const btn = $('refreshAuthBtn');
    btn.classList.add('loading');
    btn.textContent = '检测中…';
    try {
      const data = await api('api/state');
      applyServerState(data);
      state.settingsLibraries = [...(data.libraries || [])];
      renderSettings();
      const count = (data.roots || []).filter(r => r.type === 'system').length;
      showToast(count ? `已检测到 ${count} 个系统授权目录` : '未检测到系统授权目录，可直接手动添加图库路径', !count);
    } catch (err) {
      showSettingsError(`重新检测失败：${err.message || '未知错误'}`);
    } finally {
      btn.classList.remove('loading');
      btn.textContent = '重新检测授权';
    }
  }

  async function saveSettings() {
    const btn = $('settingsSaveBtn');
    btn.disabled = true;
    showSettingsError('');
    try {
      const payload = {
        libraries: state.settingsLibraries,
        default_sort: $('prefSort').value,
        default_order: $('prefOrder').value,
      };
      const res = await api('api/settings', { method: 'POST', body: JSON.stringify(payload) });
      const oldPath = state.currentPath;
      applyServerState(res.state);
      closeSettings();
      showToast('设置已保存');
      const roots = state.roots;
      if (!roots.length) {
        state.currentPath = '';
        renderNoRoots();
        return;
      }
      const stillAllowed = oldPath && roots.some(r => isWithin(oldPath, r.path));
      if (stillAllowed) {
        await navigate(oldPath, { silent: true }) || await navigate(roots[0].path);
      } else {
        await navigate(roots[0].path);
      }
    } catch (err) {
      showSettingsError(err.message || '保存设置失败');
    } finally {
      btn.disabled = false;
    }
  }

  async function clearCache() {
    try {
      const res = await api('api/cache/clear', { method: 'POST', body: '{}' });
      showToast(`已清除 ${res.removed || 0} 个缓存文件，释放 ${formatBytes(res.freed || 0)}`);
    } catch (err) {
      showToast(err.message || '清除缓存失败', true);
    }
  }

  // ---------- 侧边栏（移动端） ----------
  function openSidebar() {
    $('sidebar').classList.add('open');
    $('sidebarMask').classList.remove('hidden');
  }

  function closeSidebar() {
    $('sidebar').classList.remove('open');
    $('sidebarMask').classList.add('hidden');
  }

  // ---------- 事件绑定 ----------
  function bindEvents() {
    $('sidebarToggle').addEventListener('click', openSidebar);
    $('sidebarMask').addEventListener('click', closeSidebar);
    const sidebarCloseBtn = $('sidebarCloseBtn');
    if (sidebarCloseBtn) sidebarCloseBtn.addEventListener('click', closeSidebar);
    $('refreshBtn').addEventListener('click', async () => {
      try {
        const prevPath = state.currentPath;
        const data = await api('api/state');
        applyServerState(data);
        if (!state.roots.length) {
          state.currentPath = '';
          renderNoRoots();
          showToast('仍未检测到授权目录，可在设置里手动添加文件夹', true);
          return;
        }
        if (prevPath && state.roots.some(r => isWithin(prevPath, r.path)) && await navigate(prevPath, { silent: true })) {
          showToast('已刷新');
          return;
        }
        await navigate(state.roots[0].path, { silent: true });
        showToast('已刷新');
      } catch (err) {
        showToast(`刷新失败：${err.message || '未知错误'}`, true);
      }
    });
    $('settingsBtn').addEventListener('click', () => openSettings());
    $('addFolderSide').addEventListener('click', () => openSettings(true));
    $('settingsCloseBtn').addEventListener('click', closeSettings);
    $('settingsCancelBtn').addEventListener('click', closeSettings);
    $('settingsSaveBtn').addEventListener('click', saveSettings);
    $('refreshAuthBtn').addEventListener('click', refreshAuth);
    $('checkPermsBtn').addEventListener('click', checkPermissions);
    $('addLibraryBtn').addEventListener('click', addLibraryFromInput);
    $('newLibraryPath').addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); addLibraryFromInput(); }
    });
    $('clearCacheBtn').addEventListener('click', clearCache);
    $('settingsModal').addEventListener('click', (ev) => {
      if (ev.target === $('settingsModal')) closeSettings();
    });

    $('searchInput').addEventListener('input', debounce(() => {
      const q = $('searchInput').value.trim();
      if (q === state.q) return;
      state.q = q;
      if (state.currentPath) loadGallery(true);
    }, 280));
    $('searchInput').addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        $('searchInput').value = '';
        if (state.q) { state.q = ''; loadGallery(true); }
        $('searchInput').blur();
      }
    });

    document.querySelectorAll('#kindFilter button').forEach(btn => {
      btn.addEventListener('click', () => setFilter(btn.dataset.filter));
    });
    $('sortSelect').addEventListener('change', () => {
      state.sort = $('sortSelect').value;
      state.order = state.sort === 'name' ? 'asc' : 'desc';
      $('orderSelect').value = state.order;
      loadGallery(true);
    });
    $('orderSelect').addEventListener('change', () => {
      state.order = $('orderSelect').value;
      loadGallery(true);
    });
    $('recursiveCheck').addEventListener('change', () => {
      state.recursive = $('recursiveCheck').checked;
      loadGallery(true);
    });
    $('loadMoreBtn').addEventListener('click', () => loadGallery(false));

    // 查看器按钮
    $('lbCloseBtn').addEventListener('click', closeLightbox);
    $('lbPrev').addEventListener('click', goPrev);
    $('lbNext').addEventListener('click', goNext);
    $('lbInfoBtn').addEventListener('click', toggleLightboxInfo);
    $('lbInfoClose').addEventListener('click', toggleLightboxInfo);
    $('lbOriginalBtn').addEventListener('click', () => {
      const item = currentItem();
      if (!item) return;
      if (state.lightbox.fullLoaded) {
        showToast('当前已是全分辨率原图');
        return;
      }
      loadFullRender(item, state.lightbox.showSeq);
    });
    $('lbDownloadBtn').addEventListener('click', () => downloadOriginal(currentItem()));
    $('lbFallbackBtn').addEventListener('click', () => {
      const item = currentItem();
      if (!item) return;
      if (isDirectView(item)) downloadOriginal(item);
      else loadFullRender(item, state.lightbox.showSeq);
    });
    $('zoomIn').addEventListener('click', () => setZoom(state.lightbox.scale * 1.25));
    $('zoomOut').addEventListener('click', () => setZoom(state.lightbox.scale / 1.25));
    $('zoomReset').addEventListener('click', resetZoom);

    const stage = $('lbStage');
    stage.addEventListener('wheel', (ev) => {
      if (!state.lightbox.open) return;
      ev.preventDefault();
      const factor = ev.deltaY < 0 ? 1.12 : 1 / 1.12;
      setZoom(state.lightbox.scale * factor);
    }, { passive: false });
    stage.addEventListener('dblclick', (ev) => {
      if (ev.target !== $('lbImage')) return;
      if (Date.now() - lastTouchTs < 700) return; // 触屏双击由 pointer 手势处理，避免触发两次
      setZoom(state.lightbox.scale > 1.01 ? 1 : 2.2);
    });

    stage.addEventListener('pointerdown', (ev) => {
      const lb = state.lightbox;
      if (!lb.open) return;
      if (ev.pointerType === 'mouse' && ev.button !== 0) return;
      if (ev.pointerType === 'touch') lastTouchTs = Date.now();
      stagePointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
      try { stage.setPointerCapture(ev.pointerId); } catch (_) { /* ignore */ }

      if (stagePointers.size === 2) {
        const pts = [...stagePointers.values()];
        const rect = stage.getBoundingClientRect();
        stageGesture = {
          type: 'pinch',
          startDist: Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) || 1,
          startScale: lb.scale,
          startTx: lb.tx,
          startTy: lb.ty,
          startMidX: (pts[0].x + pts[1].x) / 2,
          startMidY: (pts[0].y + pts[1].y) / 2,
          cx: rect.left + rect.width / 2,
          cy: rect.top + rect.height / 2,
        };
        lb.dragging = false;
        stage.classList.remove('dragging');
        return;
      }

      if (stagePointers.size === 1) {
        if (lb.scale > 1.001 && ev.target === $('lbImage')) {
          lb.dragging = true;
          lb.dragStartX = ev.clientX - lb.tx;
          lb.dragStartY = ev.clientY - lb.ty;
          stage.classList.add('dragging');
          stageGesture = { type: 'drag', id: ev.pointerId, x: ev.clientX, y: ev.clientY, time: Date.now(), moved: false };
        } else if (lb.scale <= 1.001) {
          stageGesture = { type: 'swipe', id: ev.pointerId, x: ev.clientX, y: ev.clientY, time: Date.now(), moved: false };
        } else {
          stageGesture = null;
        }
      }
    });

    stage.addEventListener('pointermove', (ev) => {
      const lb = state.lightbox;
      if (!lb.open || !stagePointers.has(ev.pointerId)) return;
      stagePointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });

      if (stageGesture && stageGesture.type === 'pinch' && stagePointers.size >= 2) {
        ev.preventDefault();
        const pts = [...stagePointers.values()];
        const g = stageGesture;
        const dist = Math.hypot(pts[0].x - pts[1].x, pts[0].y - pts[1].y) || 1;
        let scale = Math.max(1, Math.min(8, g.startScale * (dist / g.startDist)));
        if (scale <= 1.001) scale = 1;
        const midX = (pts[0].x + pts[1].x) / 2;
        const midY = (pts[0].y + pts[1].y) / 2;
        if (scale === 1) {
          lb.tx = 0;
          lb.ty = 0;
        } else {
          // 保持双指初始中点下的画面内容跟随手指，同时支持双指平移
          const localX = (g.startMidX - g.cx - g.startTx) / g.startScale;
          const localY = (g.startMidY - g.cy - g.startTy) / g.startScale;
          lb.tx = midX - g.cx - scale * localX;
          lb.ty = midY - g.cy - scale * localY;
        }
        lb.scale = scale;
        applyZoom();
        return;
      }

      if (stageGesture && stageGesture.type === 'drag' && lb.dragging) {
        if (Math.hypot(ev.clientX - stageGesture.x, ev.clientY - stageGesture.y) > 8) stageGesture.moved = true;
        lb.tx = ev.clientX - lb.dragStartX;
        lb.ty = ev.clientY - lb.dragStartY;
        applyZoom();
        return;
      }

      if (stageGesture && stageGesture.type === 'swipe' && ev.pointerType !== 'mouse') {
        if (Math.hypot(ev.clientX - stageGesture.x, ev.clientY - stageGesture.y) > 10) stageGesture.moved = true;
      }
    });

    const finishPointer = (ev) => {
      const lb = state.lightbox;
      if (!stagePointers.has(ev.pointerId)) return;
      const g = stageGesture;
      const wasTouch = ev.pointerType !== 'mouse';
      stagePointers.delete(ev.pointerId);

      if (g && g.type === 'swipe' && ev.type === 'pointerup' && wasTouch && lb.open && lb.scale <= 1.001) {
        const dx = ev.clientX - g.x;
        const dy = ev.clientY - g.y;
        const dt = Date.now() - g.time;
        if (Math.abs(dx) > 55 && Math.abs(dx) > Math.abs(dy) * 1.4 && dt < 700) {
          stageGesture = null;
          if (dx < 0) goNext(); else goPrev();
          return;
        }
        // 轻点两下：放大到 2.2 倍（以点击位置为中心）或还原
        if (!g.moved && dt < 300) {
          const now = Date.now();
          if (now - lastTapTs < 340 && Math.hypot(ev.clientX - lastTapX, ev.clientY - lastTapY) < 40) {
            lastTapTs = 0;
            stageGesture = null;
            if (lb.scale > 1.001) {
              resetZoom();
            } else {
              const rect = stage.getBoundingClientRect();
              const cx = rect.left + rect.width / 2;
              const cy = rect.top + rect.height / 2;
              const target = 2.2;
              lb.scale = target;
              lb.tx = (ev.clientX - cx) * (1 - target);
              lb.ty = (ev.clientY - cy) * (1 - target);
              applyZoom();
            }
            return;
          }
          lastTapTs = now;
          lastTapX = ev.clientX;
          lastTapY = ev.clientY;
        }
      }

      // 放大状态下轻点两下还原
      if (g && g.type === 'drag' && ev.type === 'pointerup' && wasTouch && !g.moved && Date.now() - g.time < 300) {
        const now = Date.now();
        if (now - lastTapTs < 340 && Math.hypot(ev.clientX - lastTapX, ev.clientY - lastTapY) < 40) {
          lastTapTs = 0;
          stageGesture = null;
          lb.dragging = false;
          stage.classList.remove('dragging');
          resetZoom();
          return;
        }
        lastTapTs = now;
        lastTapX = ev.clientX;
        lastTapY = ev.clientY;
      }

      if (g && g.type === 'pinch') {
        stageGesture = null;
        if (stagePointers.size === 1) {
          const [remainingId, pt] = [...stagePointers.entries()][0];
          if (lb.scale > 1.001) {
            lb.dragging = true;
            lb.dragStartX = pt.x - lb.tx;
            lb.dragStartY = pt.y - lb.ty;
            stage.classList.add('dragging');
            stageGesture = { type: 'drag', id: remainingId };
          } else {
            // 双指松开后剩下一指时不触发翻页，避免误切
            stageGesture = { type: 'swipe', id: remainingId, x: pt.x, y: pt.y, time: Date.now(), moved: true };
          }
        } else if (stagePointers.size === 0) {
          lb.dragging = false;
          stage.classList.remove('dragging');
        }
        return;
      }

      if (stagePointers.size === 0) {
        lb.dragging = false;
        stage.classList.remove('dragging');
        stageGesture = null;
      }
    };
    stage.addEventListener('pointerup', finishPointer);
    stage.addEventListener('pointercancel', finishPointer);

    document.addEventListener('keydown', (ev) => {
      if (state.settingsOpen) {
        if (ev.key === 'Escape') closeSettings();
        return;
      }
      const lb = state.lightbox;
      if (!lb.open) {
        if (ev.key === 'Escape' && $('sidebar').classList.contains('open')) closeSidebar();
        return;
      }
      if (ev.key === 'Escape') { ev.preventDefault(); closeLightbox(); }
      else if (ev.key === 'ArrowLeft') { ev.preventDefault(); goPrev(); }
      else if (ev.key === 'ArrowRight') { ev.preventDefault(); goNext(); }
      else if (ev.key === '+' || ev.key === '=') { ev.preventDefault(); setZoom(lb.scale * 1.25); }
      else if (ev.key === '-') { ev.preventDefault(); setZoom(lb.scale / 1.25); }
      else if (ev.key === '0') { ev.preventDefault(); resetZoom(); }
      else if (ev.key === 'i' || ev.key === 'I') { ev.preventDefault(); toggleLightboxInfo(); }
    });
  }

  document.addEventListener('DOMContentLoaded', init);
})();
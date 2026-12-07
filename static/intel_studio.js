/* BrandPilot AI — Social Media Trend Intelligence Engine Frontend
 * Integrates:
 *   1. AI-Powered 30-Day Content Calendar Generator & Account Profiles (#scr-calendar)
 *   2. Live Trending Audio & Music Discovery (#scr-audio)
 *   3. Genre-Based Trending Reels & Shorts Discovery + AI Video Analysis (#scr-reels)
 *   4. Centralized Saved Intelligence, Provider Status & Contextual Rail
 */
(function () {
  'use strict';

  const INTEL = {
    genres: [],
    profiles: [],
    calendars: [],
    briefs: {},
    activeProfileId: '',
    activeCalendar: null,
    calView: 'month',
    calFilters: { platform: 'ALL', pillar: 'ALL', status: 'ALL', search: '' },
    trendsData: null,
    audioData: null,
    audioList: [],
    videoData: null,
    videoList: [],
    savedItems: [],
    providers: null,
    dragEntryId: null,
  };

  function _authFetch(url, opts) {
    return API.call(url, opts || {});
  }

  function _badgeColor(lifecycle) {
    const l = String(lifecycle || '').toLowerCase();
    if (l === 'viral' || l === 'emerging') return 'chip-green';
    if (l === 'rising') return 'chip-blue';
    if (l === 'peak') return 'chip-amber';
    return 'chip-gray';
  }

  function _statusColor(status) {
    const s = String(status || '').toLowerCase();
    if (s === 'published' || s === 'approved') return 'chip-green';
    if (s === 'in production' || s === 'ready for review') return 'chip-blue';
    return 'chip-gray';
  }

  function _skeletonCards(n, msg) {
    return `<div class="card card-p" style="margin-bottom:14px">${spin(msg || 'Loading intelligence…')}</div>`
      + `<div class="grid3">${Array.from({ length: n || 3 }).map(() =>
        '<div class="card card-p" style="min-height:130px;opacity:.45;background:linear-gradient(90deg,var(--surface) 25%,var(--surface2) 50%,var(--surface) 75%)"><div style="height:14px;width:60%;background:var(--surface2);border-radius:6px;margin-bottom:10px"></div><div style="height:10px;width:88%;background:var(--surface2);border-radius:6px;margin-bottom:8px"></div><div style="height:10px;width:45%;background:var(--surface2);border-radius:6px"></div></div>'
      ).join('')}</div>`;
  }

  function _activeProfile() {
    return INTEL.profiles.find(p => p.id === INTEL.activeProfileId) || INTEL.profiles[0] || null;
  }

  async function ensureIntelBoot(force) {
    if (!force && INTEL.genres.length && INTEL.profiles.length) return;
    try {
      const [gRes, pRes, provRes, sRes] = await Promise.all([
        fetch('/api/intel/genres').then(r => r.json()).catch(() => ({ genres: [] })),
        _authFetch('/api/intel/profiles').catch(() => ({ profiles: [] })),
        fetch('/api/intel/providers').then(r => r.json()).catch(() => null),
        _authFetch('/api/intel/saved').catch(() => ({ items: [] })),
      ]);
      INTEL.genres = gRes.genres || [];
      INTEL.profiles = pRes.profiles || [];
      if (!INTEL.activeProfileId && INTEL.profiles.length) {
        INTEL.activeProfileId = INTEL.profiles[0].id;
      }
      INTEL.providers = provRes;
      INTEL.savedItems = sRes.items || [];
    } catch (e) {
      console.warn('Intel boot:', e);
    }
  }

  function _genreOptions(selected) {
    const list = INTEL.genres.length ? INTEL.genres.map(g => g.name) : ['Food', 'Fashion', 'Fitness', 'Beauty', 'Gaming', 'Technology', 'Education', 'Travel', 'Business', 'Entertainment'];
    return list.map(g => `<option value="${escA(g)}" ${String(selected || '').toLowerCase() === g.toLowerCase() ? 'selected' : ''}>${esc(g)}</option>`).join('');
  }

  function _countryOptions(selected) {
    return ['India', 'USA', 'UK', 'UAE', 'Canada', 'Australia'].map(c =>
      `<option value="${c}" ${String(selected || 'India').toLowerCase() === c.toLowerCase() ? 'selected' : ''}>${c}</option>`
    ).join('');
  }

  function _langOptions(selected) {
    return ['Hinglish', 'Hindi', 'English', 'Punjabi', 'Marathi', 'Tamil', 'Telugu', 'Other'].map(l =>
      `<option value="${l}" ${String(selected || 'Hinglish').toLowerCase() === l.toLowerCase() ? 'selected' : ''}>${l}</option>`
    ).join('');
  }

  /* =========================================================================
   * ACCOUNT PROFILE CONFIGURATION MODAL & MULTI-PROFILE SWITCHER
   * ========================================================================= */
  window.openIntelProfileModal = async function (profileId) {
    await ensureIntelBoot();
    const p = profileId ? (INTEL.profiles.find(x => x.id === profileId) || {}) : (_activeProfile() || {});
    const plats = new Set(p.platforms || ['Instagram', 'YouTube']);
    const objs = new Set(p.objectives || ['Increase reach', 'Increase engagement']);
    const days = new Set(p.preferred_days || ['Mon', 'Tue', 'Wed', 'Thu', 'Fri']);
    const fmts = new Set(p.content_formats || ['Reels', 'Shorts', 'Carousels']);

    const checkGroup = (cls, items, activeSet) => `<div style="display:flex;gap:8px;flex-wrap:wrap">${items.map(it =>
      `<label style="display:inline-flex;align-items:center;gap:5px;font-size:12.5px;padding:4px 9px;border:1px solid var(--border);border-radius:8px;background:var(--bg);cursor:pointer"><input type="checkbox" class="${cls}" value="${escA(it)}" ${activeSet.has(it) ? 'checked' : ''}> ${esc(it)}</label>`
    ).join('')}</div>`;

    const body = `<div class="mgrid">
      <div class="full" style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;padding-bottom:10px;border-bottom:1px solid var(--border)">
        <div style="font-size:12.5px;color:var(--ink2)">Saved Profiles: <b>${INTEL.profiles.length}</b></div>
        <div style="display:flex;gap:6px">
          <button class="btn btn-ghost btn-sm" onclick="window.openIntelProfileModal('__new__')">+ New Account Profile</button>
        </div>
      </div>
      <div><label class="lbl">Account Name</label><input class="inp" id="ipName" value="${escA(profileId === '__new__' ? '' : (p.account_name || ''))}" placeholder="e.g. BrandPilot Studio"></div>
      <div><label class="lbl">Category</label><select class="inp" id="ipCat">${['Creator', 'Business', 'Personal Brand'].map(x => `<option ${p.category === x ? 'selected' : ''}>${x}</option>`).join('')}</select></div>
      <div><label class="lbl">Instagram Username</label><input class="inp mono" id="ipIgUser" value="${escA(profileId === '__new__' ? '' : (p.instagram_username || ''))}" placeholder="@handle"></div>
      <div><label class="lbl">Instagram URL</label><input class="inp" id="ipIgUrl" value="${escA(profileId === '__new__' ? '' : (p.instagram_url || ''))}" placeholder="https://instagram.com/..."></div>
      <div><label class="lbl">YouTube Channel URL</label><input class="inp" id="ipYtUrl" value="${escA(profileId === '__new__' ? '' : (p.youtube_url || ''))}" placeholder="https://youtube.com/@..."></div>
      <div><label class="lbl">Website URL</label><input class="inp" id="ipWebUrl" value="${escA(profileId === '__new__' ? '' : (p.website_url || ''))}" placeholder="https://..."></div>

      <div><label class="lbl">Industry</label><input class="inp" id="ipIndustry" value="${escA(p.industry || '')}" placeholder="e.g. Consumer Tech / F&B"></div>
      <div><label class="lbl">Genre</label><select class="inp" id="ipGenre">${_genreOptions(p.genre || 'Technology')}</select></div>
      <div><label class="lbl">Niche</label><input class="inp" id="ipNiche" value="${escA(p.niche || '')}" placeholder="e.g. AI Productivity"></div>
      <div><label class="lbl">Sub-Niche</label><input class="inp" id="ipSubNiche" value="${escA(p.sub_niche || '')}" placeholder="e.g. Solo Creators"></div>

      <div><label class="lbl">Target Country</label><select class="inp" id="ipCountry">${_countryOptions(p.target_country || 'India')}</select></div>
      <div><label class="lbl">State / City / Region</label><input class="inp" id="ipRegion" value="${escA(p.region || '')}" placeholder="e.g. Maharashtra / Mumbai"></div>
      <div><label class="lbl">Age Group</label><select class="inp" id="ipAge">${['13-17', '18-24', '18-34', '25-44', '35-54', 'All Ages'].map(x => `<option ${p.age_group === x ? 'selected' : ''}>${x}</option>`).join('')}</select></div>
      <div><label class="lbl">Gender</label><select class="inp" id="ipGender">${['All', 'Female', 'Male', 'Balanced'].map(x => `<option ${p.gender === x ? 'selected' : ''}>${x}</option>`).join('')}</select></div>
      <div><label class="lbl">Preferred Language</label><select class="inp" id="ipLang">${_langOptions(p.preferred_language || 'Hinglish')}</select></div>
      <div><label class="lbl">Brand Personality</label><select class="inp" id="ipPersona">${['Relatable', 'Premium', 'Professional', 'Educational', 'Entertaining', 'Funny', 'Bold', 'Inspirational', 'Luxury', 'Minimal', 'Custom'].map(x => `<option ${p.brand_personality === x ? 'selected' : ''}>${x}</option>`).join('')}</select></div>

      <div class="full"><label class="lbl">Audience Interests (comma-separated)</label><input class="inp" id="ipInterests" value="${escA((p.audience_interests || []).join(', '))}" placeholder="AI tools, editing hacks, monetization"></div>
      <div class="full"><label class="lbl">Audience Pain Points (comma-separated)</label><input class="inp" id="ipPains" value="${escA((p.pain_points || []).join(', '))}" placeholder="Low reach, inconsistent posting, lack of ideas"></div>
      <div class="full"><label class="lbl">Social Media Platforms</label>${checkGroup('ipPlatCb', ['Instagram', 'YouTube', 'Facebook', 'LinkedIn', 'TikTok', 'X', 'Pinterest'], plats)}</div>
      <div class="full"><label class="lbl">Content Objectives</label>${checkGroup('ipObjCb', ['Increase followers', 'Increase reach', 'Increase engagement', 'Generate leads', 'Generate sales', 'Increase brand awareness', 'Build authority', 'Increase website traffic', 'Build a community'], objs)}</div>
      <div class="full"><label class="lbl">Content Formats</label>${checkGroup('ipFmtCb', ['Reels', 'Shorts', 'Carousels', 'Stories', 'Static Posts', 'Long-form Video', 'LinkedIn Posts'], fmts)}</div>
      <div><label class="lbl">Posts Per Week</label><input class="inp mono" type="number" min="1" max="21" id="ipPpw" value="${Number(p.posts_per_week || 5)}"></div>
      <div><label class="lbl">Preferred Posting Time</label><input class="inp" id="ipTime" value="${escA(p.preferred_time || '19:00 IST (Estimate)')}"></div>
      <div class="full"><label class="lbl">Preferred Posting Days</label>${checkGroup('ipDayCb', ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'], days)}</div>
      <div class="full"><label class="lbl">Monthly Campaign Objective</label><input class="inp" id="ipCampaign" value="${escA(p.campaign_objective || '')}" placeholder="e.g. Launch creator workshop & grow newsletter leads"></div>
      <input type="hidden" id="ipEditingId" value="${profileId === '__new__' ? '' : escA(p.id || '')}">
    </div>`;

    const foot = `${(profileId !== '__new__' && p.id && INTEL.profiles.length > 1) ? `<button class="btn btn-ghost btn-sm" style="color:var(--red);margin-right:auto" onclick="window._deleteIntelProfile('${escA(p.id)}')">Delete</button>` : ''}
      <button class="btn btn-ghost btn-sm" onclick="closeModal()">Cancel</button>
      <button class="btn btn-primary btn-sm" onclick="window._saveIntelProfile()">💾 Save Account Profile</button>`;
    openModal(profileId === '__new__' ? '➕ New Account Profile' : '⚙️ Account & Audience Configuration', body, foot);
  };

  window._saveIntelProfile = async function () {
    const vals = cls => Array.from(document.querySelectorAll('.' + cls + ':checked')).map(x => x.value);
    const payload = {
      id: $('ipEditingId').value || undefined,
      account_name: $('ipName').value.trim() || 'Brand Account',
      category: $('ipCat').value,
      instagram_username: $('ipIgUser').value.trim(),
      instagram_url: $('ipIgUrl').value.trim(),
      youtube_url: $('ipYtUrl').value.trim(),
      website_url: $('ipWebUrl').value.trim(),
      industry: $('ipIndustry').value.trim(),
      genre: $('ipGenre').value,
      niche: $('ipNiche').value.trim(),
      sub_niche: $('ipSubNiche').value.trim(),
      target_country: $('ipCountry').value,
      region: $('ipRegion').value.trim(),
      age_group: $('ipAge').value,
      gender: $('ipGender').value,
      preferred_language: $('ipLang').value,
      brand_personality: $('ipPersona').value,
      audience_interests: $('ipInterests').value,
      pain_points: $('ipPains').value,
      platforms: vals('ipPlatCb'),
      objectives: vals('ipObjCb'),
      content_formats: vals('ipFmtCb'),
      preferred_days: vals('ipDayCb'),
      posts_per_week: Number($('ipPpw').value || 5),
      preferred_time: $('ipTime').value.trim(),
      campaign_objective: $('ipCampaign').value.trim(),
      is_default: true,
    };
    try {
      const r = await _authFetch('/api/intel/profiles', { method: 'POST', body: JSON.stringify(payload) });
      INTEL.profiles = r.profiles || [];
      if (r.profile && r.profile.id) INTEL.activeProfileId = r.profile.id;
      closeModal();
      toast('Account profile saved ✓');
      renderCalendarScreen();
    } catch (e) {
      toast('Profile save failed: ' + e.message);
    }
  };

  window._deleteIntelProfile = async function (pid) {
    if (!confirm('Delete this saved account profile?')) return;
    try {
      const r = await _authFetch('/api/intel/profiles?id=' + encodeURIComponent(pid), { method: 'DELETE' });
      INTEL.profiles = r.profiles || [];
      INTEL.activeProfileId = INTEL.profiles[0]?.id || '';
      closeModal();
      toast('Profile deleted');
      renderCalendarScreen();
    } catch (e) {
      toast('Delete failed: ' + e.message);
    }
  };

  /* =========================================================================
   * MODULE 1: 30-DAY CONTENT CALENDAR & REAL-TIME TREND ENGINE
   * ========================================================================= */
  window.loadCalendarModule = async function () {
    const host = $('calendarRoot');
    if (!host) return;
    host.innerHTML = _skeletonCards(3, 'Loading account profiles & content calendars…');
    await ensureIntelBoot();
    try {
      const res = await _authFetch('/api/intel/calendar');
      INTEL.calendars = res.calendars || [];
      INTEL.activeCalendar = res.calendar || null;
      INTEL.briefs = res.briefs || {};
      renderCalendarScreen();
    } catch (e) {
      host.innerHTML = `<div class="card card-p">${errRetry('loadCalendarModule', e.message)}</div>`;
    }
  };

  function renderCalendarScreen() {
    const host = $('calendarRoot');
    if (!host) return;
    const p = _activeProfile();
    const cal = INTEL.activeCalendar;

    const profSelectHtml = INTEL.profiles.map(pr =>
      `<option value="${escA(pr.id)}" ${pr.id === INTEL.activeProfileId ? 'selected' : ''}>${esc(pr.account_name)} · ${esc(pr.genre)} (${esc(pr.target_country)})</option>`
    ).join('');

    const calSelectHtml = INTEL.calendars.map(c =>
      `<option value="${escA(c.id)}" ${cal && c.id === cal.id ? 'selected' : ''}>${esc(c.title)} (${c.entry_count}d)</option>`
    ).join('');

    const activeBrief = (p && INTEL.briefs && INTEL.briefs[p.id]) || {};
    const igPrefill = (p && (p.instagram_url || p.instagram_username)) || '';
    const briefPrefill = activeBrief.custom_brief || '';

    let html = `
      <div class="card card-p" style="margin-bottom:14px;border-color:rgba(37,99,235,.22);background:linear-gradient(135deg,#f8fbff 0%,#ffffff 100%)">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px">
          <div>
            <b style="font-size:14px;display:inline-flex;align-items:center;gap:7px"><svg class="svg-ic" style="color:var(--blue)" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35"/></svg>AI Instagram Profile &amp; Custom Strategy Analyzer</b>
            <div style="font-size:12px;color:var(--ink2)">Instagram profile link daalein ya niche/content requirements type karein — BrandPilot profile audit karke calendar tailor kar dega.</div>
          </div>
          ${(activeBrief.sources_used && activeBrief.sources_used.length) ? `<span class="chip chip-green">${esc(activeBrief.sources_used.join(' + '))}</span>` : ''}
        </div>
        <div class="intel-analyzer-grid">
          <div>
            <label class="lbl">Instagram Profile Link / @handle</label>
            <input class="inp" id="calAnalyzeIgInp" value="${escA(igPrefill)}" placeholder="https://instagram.com/username or @handle">
          </div>
          <div>
            <label class="lbl">Niche, Audience &amp; What Content You Want (Optional)</label>
            <input class="inp" id="calAnalyzeBriefInp" value="${escA(briefPrefill)}" placeholder="e.g. Hinglish tech & AI reviews for Mumbai founders, funny + educational Reels for leads">
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn btn-ghost btn-sm" id="calAnalyzeBtn" onclick="window._analyzeCalendarTarget(false)">Analyze Profile</button>
            <button class="btn btn-primary btn-sm" id="calAnalyzeGenBtn" onclick="window._analyzeCalendarTarget(true)">Analyze &amp; Generate</button>
          </div>
        </div>
        ${activeBrief.analysis_summary ? `<div style="margin-top:10px;padding:9px 12px;border-radius:10px;background:#fff;border:1px solid var(--border);font-size:12.5px;color:var(--ink2);line-height:1.5">
          <b>🧠 Audit Summary:</b> ${esc(activeBrief.analysis_summary)}
          ${activeBrief.followers != null ? ` <span class="chip chip-blue" style="margin-left:6px">${Number(activeBrief.followers).toLocaleString()} followers</span>` : ''}
        </div>` : ''}
      </div>

      <div class="card card-p" style="margin-bottom:16px">
        <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:end">
          <div style="flex:1.6;min-width:220px">
            <label class="lbl">Active Account Profile</label>
            <div style="display:flex;gap:8px">
              <select class="inp" id="calProfileSel" onchange="window._switchIntelProfile(this.value)">${profSelectHtml}</select>
              <button class="btn btn-ghost btn-sm" onclick="window.openIntelProfileModal()">⚙️ Configure</button>
            </div>
          </div>
          <div style="min-width:130px">
            <label class="lbl">Date Range</label>
            <select class="inp" id="calRangeSel" onchange="window._toggleCustomRange(this.value)">
              <option value="30d">Full 30 Days</option>
              <option value="15d">15 Days</option>
              <option value="7d">7 Days</option>
              <option value="custom">Custom Range</option>
            </select>
          </div>
          <div id="calCustomWrap" style="display:none;gap:8px">
            <div><label class="lbl">Start</label><input type="date" class="inp" id="calStartDt"></div>
            <div><label class="lbl">End</label><input type="date" class="inp" id="calEndDt"></div>
          </div>
          <div style="display:flex;align-items:center;gap:12px;padding-bottom:6px">
            <label style="font-size:12.5px;display:inline-flex;align-items:center;gap:6px;cursor:pointer"><input type="checkbox" id="calEvergreenCb"> Evergreen Only</label>
            <label style="font-size:12.5px;display:inline-flex;align-items:center;gap:6px;cursor:pointer"><input type="checkbox" id="calRefreshTrendsCb" checked> Refresh Live Trends</label>
          </div>
          <div style="margin-left:auto;display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn btn-ghost btn-sm" onclick="window._runLiveTrendResearch()">📡 Research Live Trends</button>
            <button class="btn btn-primary btn-sm" id="calGenBtn" onclick="window._generateCalendarNow()">✨ Generate Calendar</button>
          </div>
        </div>
        ${p ? `<div style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border);display:flex;gap:8px;flex-wrap:wrap;font-size:12px;color:var(--ink2)">
          <span class="chip chip-blue">${esc(p.genre)}${p.sub_niche ? ' · ' + esc(p.sub_niche) : ''}</span>
          <span class="chip chip-gray">${esc(p.target_country)}${p.region ? ' · ' + esc(p.region) : ''}</span>
          <span class="chip chip-gray">${esc(p.preferred_language)}</span>
          <span class="chip chip-gray">${esc(p.brand_personality)}</span>
          <span class="chip chip-gray">${(p.platforms || []).join(', ')}</span>
          <button class="linkish" style="margin-left:auto" onclick="window.openSavedIntelModal()">🗂️ Saved Library (${INTEL.savedItems.length})</button>
          <button class="linkish" onclick="window.openProviderStatusModal()">🔌 API Providers &amp; Quotas</button>
        </div>` : ''}
      </div>`;

    if (INTEL.trendsData && (INTEL.trendsData.trends || []).length) {
      html += _renderLiveResearchPanel(INTEL.trendsData);
    }

    if (!cal || !(cal.entries || []).length) {
      html += `<div class="card card-p" style="text-align:center;padding:42px 24px">
        <div style="font-size:34px;margin-bottom:8px">📅</div>
        <b style="font-size:16px">No Content Calendar Generated Yet</b>
        <p style="color:var(--ink2);font-size:13.5px;max-width:520px;margin:8px auto 18px;line-height:1.6">
          Configure your niche, country &amp; audience above, then click <b>Generate Calendar</b>. BrandPilot will pull live trends, trending audio &amp; viral short-form patterns before drafting your 30-day multi-platform strategy.
        </p>
        <button class="btn btn-primary" onclick="window._generateCalendarNow()">✨ Generate My 30-Day Strategy</button>
      </div>`;
      host.innerHTML = html;
      return;
    }

    const entries = cal.entries || [];
    const bal = cal.balance_summary || {};
    const pillars = ['ALL', ...Object.keys(bal)];
    const platOpts = ['ALL', 'Instagram', 'YouTube', 'Facebook', 'LinkedIn', 'TikTok', 'X', 'Pinterest'];
    const statOpts = ['ALL', 'Planned', 'In Production', 'Ready for Review', 'Approved', 'Published'];

    const filtered = entries.filter(e => {
      const f = INTEL.calFilters;
      const st = e.strategy || {};
      if (f.platform !== 'ALL' && (e.primary_platform || '').toLowerCase() !== f.platform.toLowerCase()) return false;
      if (f.pillar !== 'ALL' && (st.content_pillar || '') !== f.pillar) return false;
      if (f.status !== 'ALL' && (e.status || 'Planned') !== f.status) return false;
      if (f.search) {
        const hay = `${st.content_title || ''} ${st.relevant_trend || ''} ${e.hooks?.primary_hook || ''}`.toLowerCase();
        if (!hay.includes(f.search.toLowerCase())) return false;
      }
      return true;
    });

    const maxPillar = Math.max(1, ...Object.values(bal).map(Number));
    const pillarChartHtml = Object.entries(bal).map(([k, v]) =>
      `<div style="flex:1;min-width:95px"><div style="display:flex;justify-content:space-between;font-size:11px;margin-bottom:4px"><span>${esc(k)}</span><b class="mono">${v}</b></div><div style="height:6px;background:var(--surface2);border-radius:100px;overflow:hidden"><div style="height:100%;width:${Math.round((v / maxPillar) * 100)}%;background:var(--blue);border-radius:100px"></div></div></div>`
    ).join('');

    html += `
      <div class="card card-p" style="margin-bottom:16px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px">
          <div>
            <b style="font-size:15.5px">${esc(cal.title)}</b>
            <div class="mono" style="font-size:11.5px;color:var(--ink2);margin-top:2px">${esc(cal.start_date)} → ${esc(cal.end_date)} · ${esc(cal.timezone)} · ${entries.length} entries</div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            ${INTEL.calendars.length > 1 ? `<select class="inp" style="width:auto;padding:6px 28px 6px 10px;font-size:12px" onchange="window._switchCalendar(this.value)">${calSelectHtml}</select>` : ''}
            <button class="btn btn-ghost btn-sm" onclick="window._exportCalendar('csv')">⬇ CSV</button>
            <button class="btn btn-ghost btn-sm" onclick="window._exportCalendar('md')">⬇ Brief (.md)</button>
            <button class="btn btn-ghost btn-sm" onclick="window._exportCalendar('json')">⬇ JSON</button>
          </div>
        </div>
        <div style="display:flex;gap:14px;flex-wrap:wrap;margin-bottom:12px">${pillarChartHtml}</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;padding-top:12px;border-top:1px solid var(--border)">
          <div class="deal-tabs" style="margin:0;border:none">
            <button class="${INTEL.calView === 'month' ? 'on' : ''}" onclick="window._setCalView('month')">📆 Monthly Grid</button>
            <button class="${INTEL.calView === 'week' ? 'on' : ''}" onclick="window._setCalView('week')">🗓️ Weekly</button>
            <button class="${INTEL.calView === 'list' ? 'on' : ''}" onclick="window._setCalView('list')">📋 Daily Table</button>
          </div>
          <select class="inp" style="width:auto;padding:6px 26px 6px 10px;font-size:12px" onchange="window._setCalFilter('platform',this.value)">${platOpts.map(o => `<option ${INTEL.calFilters.platform === o ? 'selected' : ''} value="${o}">${o === 'ALL' ? 'All Platforms' : o}</option>`).join('')}</select>
          <select class="inp" style="width:auto;padding:6px 26px 6px 10px;font-size:12px" onchange="window._setCalFilter('pillar',this.value)">${pillars.map(o => `<option ${INTEL.calFilters.pillar === o ? 'selected' : ''} value="${escA(o)}">${o === 'ALL' ? 'All Pillars' : o}</option>`).join('')}</select>
          <select class="inp" style="width:auto;padding:6px 26px 6px 10px;font-size:12px" onchange="window._setCalFilter('status',this.value)">${statOpts.map(o => `<option ${INTEL.calFilters.status === o ? 'selected' : ''} value="${o}">${o === 'ALL' ? 'All Status' : o}</option>`).join('')}</select>
          <input class="inp" style="width:170px;padding:6px 10px;font-size:12px" placeholder="Search topic/hook..." value="${escA(INTEL.calFilters.search)}" oninput="window._setCalFilter('search',this.value)">
        </div>
      </div>`;

    if (!filtered.length) {
      html += '<div class="card card-p" style="text-align:center;color:var(--ink2)">No calendar entries match your active filters.</div>';
    } else if (INTEL.calView === 'list') {
      html += `<div class="card table-wrap-x"><table><thead><tr><th>Day / Date</th><th>Title &amp; Trend</th><th>Platform</th><th>Pillar</th><th>Status</th><th>Actions</th></tr></thead><tbody>`
        + filtered.map(e => {
          const st = e.strategy || {};
          return `<tr>
            <td><b>Day ${e.day_number}</b><br><span style="color:var(--ink3);font-size:11px">${esc(e.publish_date)} (${esc(e.weekday || '')})</span></td>
            <td><b style="cursor:pointer;color:var(--blue)" onclick="window.openCalEntryModal('${escA(e.id)}')">${esc(st.content_title || '')}</b><br><span style="font-size:11.5px;color:var(--ink2)">🔥 ${esc(st.relevant_trend || '')}</span></td>
            <td>${esc(e.primary_platform)} · ${esc(e.primary_format)}</td>
            <td><span class="chip chip-gray">${esc(st.content_pillar || '')}</span></td>
            <td><span class="chip ${_statusColor(e.status)}">${e.locked ? 'Locked · ' : ''}${esc(e.status || 'Planned')}</span></td>
            <td><button class="btn btn-ghost btn-sm" onclick="window.openCalEntryModal('${escA(e.id)}')">Inspect &amp; Edit</button></td>
          </tr>`;
        }).join('') + '</tbody></table></div>';
    } else {
      const shown = INTEL.calView === 'week' ? filtered.slice(0, 7) : filtered;
      html += `<div style="font-size:11.5px;color:var(--ink3);margin-bottom:10px">Click any card to view full word-for-word spoken script, carousel slides, captions &amp; platform angles — or drag &amp; drop cards to reschedule dates.</div>`;
      html += `<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(min(275px,100%),1fr));gap:14px">` + shown.map(e => {
        const st = e.strategy || {};
        const hook = (e.hooks && e.hooks.primary_hook) || '';
        const concept = st.main_content_concept || '';
        const trendTxt = st.relevant_trend || '';
        return `<div class="card" draggable="true" ondragstart="window._onEntryDragStart(event,'${escA(e.id)}')" ondragover="event.preventDefault()" ondrop="window._onEntryDrop(event,'${escA(e.publish_date)}')" onclick="window.openCalEntryModal('${escA(e.id)}')" style="padding:15px;cursor:pointer;display:flex;flex-direction:column;gap:9px;transition:transform .15s,border-color .15s" onmouseover="this.style.borderColor='var(--blue)'" onmouseout="this.style.borderColor='var(--border)'">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
            <span class="mono" style="font-size:11px;font-weight:700;color:var(--blue)">DAY ${e.day_number} · ${esc(e.weekday || '')} · ${esc(e.publish_date)}</span>
            <span class="chip ${_statusColor(e.status)}" style="font-size:9.5px;padding:2px 7px">${e.locked ? '🔒 ' : ''}${esc(e.status || 'Planned')}</span>
          </div>
          <div style="font-weight:750;font-size:14px;line-height:1.35;color:var(--ink)">${esc(st.content_title || '')}</div>
          ${hook ? `<div style="font-size:12px;line-height:1.45;padding:7px 9px;border-radius:8px;background:#f4f7ff;border-left:3px solid var(--blue);color:var(--ink)"><b>🪝 Hook:</b> ${esc(hook)}</div>` : ''}
          ${concept ? `<div style="font-size:11.5px;color:var(--ink2);line-height:1.45;flex:1">${esc(concept.slice(0, 125))}${concept.length > 125 ? '…' : ''}</div>` : '<div style="flex:1"></div>'}
          ${trendTxt ? `<div style="font-size:11px;color:var(--ink3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">🔥 ${esc(trendTxt)}</div>` : ''}
          <div style="display:flex;gap:5px;flex-wrap:wrap;align-items:center;padding-top:8px;border-top:1px solid var(--border)">
            <span class="chip chip-blue" style="font-size:9.5px;padding:2px 7px">${esc(e.primary_platform)} · ${esc(e.primary_format)}</span>
            <span class="chip chip-gray" style="font-size:9.5px;padding:2px 7px">${esc(st.content_pillar || '')}</span>
            <button class="btn btn-ghost btn-sm" style="margin-left:auto;padding:3px 8px;font-size:11px" onclick="event.stopPropagation();window._sendCalEntryToVideo('${escA(e.id)}')">🎬 Video</button>
          </div>
        </div>`;
      }).join('') + '</div>';
    }

    host.innerHTML = html;
  }

  function _renderLiveResearchPanel(trData) {
    const items = (trData.trends || []).slice(0, 6);
    const ai = trData.ai_intelligence || {};
    const lims = trData.limitations || [];
    return `<div class="card card-p" style="margin-bottom:16px">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">
        <div><b style="font-size:14.5px">📡 Live Trend Intelligence (${esc(trData.genre)} · ${esc(trData.country)})</b>
        <div class="mono" style="font-size:11px;color:var(--ink3)">Detected ${new Date(trData.fetched_at).toLocaleString()} ${trData.cached ? '· cached' : '· fresh'}</div></div>
        <div style="display:flex;gap:6px;flex-wrap:wrap">${(ai.trending_hashtags || []).slice(0, 5).map(h => `<span class="chip chip-blue">${esc(h)}</span>`).join('')}</div>
      </div>
      ${lims.length ? `<div class="priv-note" style="margin-bottom:10px"><span>ℹ️</span><span style="flex:1">${lims.map(esc).join(' ')}</span><button class="btn btn-ghost btn-sm" style="flex:none" onclick="go('instagram')">🔗 Connect Socials</button></div>` : ''}
      <div class="grid2" style="gap:10px">
        ${items.map((t, i) => `<div style="border:1px solid var(--border);border-radius:10px;padding:10px 12px;background:var(--bg)">
          <div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">
            <b style="font-size:12.5px;line-height:1.35">${esc(t.name)}</b>
            <span class="chip ${_badgeColor(t.lifecycle)}" style="flex:none">${esc(t.lifecycle)} · ${t.relevance_score}</span>
          </div>
          <div style="font-size:11px;color:var(--ink2);margin-top:4px">${esc(t.source)} · ${esc(t.popularity_signal || '')}</div>
          <div style="margin-top:6px;display:flex;gap:8px">
            <button class="linkish" style="font-size:11.5px" onclick="window._saveIntelItem('trend','${escA(t.id)}',${i})">💾 Save Trend</button>
            ${t.url ? `<a href="${escA(t.url)}" target="_blank" rel="noopener" style="font-size:11.5px;color:var(--blue);text-decoration:none">Source ↗</a>` : ''}
          </div>
        </div>`).join('')}
      </div>
    </div>`;
  }

  window._switchIntelProfile = function (pid) { INTEL.activeProfileId = pid; renderCalendarScreen(); };
  window._toggleCustomRange = function (val) { const w = $('calCustomWrap'); if (w) w.style.display = val === 'custom' ? 'flex' : 'none'; };
  window._setCalView = function (v) { INTEL.calView = v; renderCalendarScreen(); };
  window._setCalFilter = function (k, v) { INTEL.calFilters[k] = v; renderCalendarScreen(); };
  window._switchCalendar = async function (cid) {
    try {
      const r = await _authFetch('/api/intel/calendar?id=' + encodeURIComponent(cid));
      INTEL.activeCalendar = r.calendar;
      renderCalendarScreen();
    } catch (e) { toast('Load failed: ' + e.message); }
  };

  window._runLiveTrendResearch = async function () {
    const p = _activeProfile() || {};
    toast('Researching live niche trends, news & viral signals…');
    try {
      INTEL.trendsData = await _authFetch('/api/intel/trends/research', {
        method: 'POST',
        body: JSON.stringify({ profile_id: p.id, genre: p.genre, niche: p.niche, country: p.target_country, region: p.region, force_refresh: true }),
      });
      renderCalendarScreen();
      toast('Live trend research updated ✓');
    } catch (e) { toast('Trend research failed: ' + e.message); }
  };

  window._analyzeCalendarTarget = async function (alsoGenerate) {
    const igInp = ($('calAnalyzeIgInp')?.value || '').trim();
    const briefInp = ($('calAnalyzeBriefInp')?.value || '').trim();
    if (!igInp && !briefInp) {
      toast('Enter an Instagram profile link/@username or describe your niche & content style');
      return;
    }
    const btn = $(alsoGenerate ? 'calAnalyzeGenBtn' : 'calAnalyzeBtn');
    if (btn) { btn.disabled = true; btn.textContent = 'Analyzing…'; }
    toast('Analyzing Instagram profile & niche strategy…');
    try {
      const p = _activeProfile() || {};
      const r = await _authFetch('/api/intel/profiles/analyze', {
        method: 'POST',
        body: JSON.stringify({
          profile_id: p.id || '',
          instagram_input: igInp,
          custom_brief: briefInp,
        }),
      });
      INTEL.profiles = r.profiles || INTEL.profiles;
      if (r.profile && r.profile.id) {
        INTEL.activeProfileId = r.profile.id;
        INTEL.briefs = INTEL.briefs || {};
        if (r.analysis) INTEL.briefs[r.profile.id] = r.analysis;
      }
      renderCalendarScreen();
      toast(`Profile analyzed & applied (${r.profile?.genre || ''} · ${r.profile?.niche || ''}) ✓`);
      if (alsoGenerate) {
        await window._generateCalendarNow();
      }
    } catch (e) {
      toast('Analyze error: ' + e.message);
    } finally {
      const b2 = $(alsoGenerate ? 'calAnalyzeGenBtn' : 'calAnalyzeBtn');
      if (b2) { b2.disabled = false; b2.textContent = alsoGenerate ? '⚡ Analyze & Generate' : '🔍 Analyze Profile'; }
    }
  };

  window._generateCalendarNow = async function () {
    const btn = $('calGenBtn');
    const igInp = ($('calAnalyzeIgInp')?.value || '').trim();
    const briefInp = ($('calAnalyzeBriefInp')?.value || '').trim();
    const curProf = _activeProfile() || {};
    const curBrief = (curProf.id && INTEL.briefs && INTEL.briefs[curProf.id]) || {};
    const briefDirty = briefInp && briefInp !== (curBrief.custom_brief || '');
    const igDirty = igInp && igInp !== (curProf.instagram_url || curProf.instagram_username || '');
    if (briefDirty || igDirty) {
      await window._analyzeCalendarTarget(false);
    }
    if (btn) { btn.disabled = true; btn.textContent = 'Starting…'; }
    toast('Starting live trend research & multi-platform calendar generation…');
    try {
      const p = _activeProfile() || {};
      const startRes = await _authFetch('/api/intel/calendar/generate', {
        method: 'POST',
        body: JSON.stringify({
          profile_id: p.id,
          range_type: $('calRangeSel')?.value || '30d',
          start_date: $('calStartDt')?.value || '',
          end_date: $('calEndDt')?.value || '',
          evergreen_only: Boolean($('calEvergreenCb')?.checked),
          refresh_trends: $('calRefreshTrendsCb') ? $('calRefreshTrendsCb').checked : true,
          async: true,
        }),
      });
      let finalRes = startRes;
      if (startRes.job_id) {
        for (let attempt = 0; attempt < 90; attempt++) {
          await new Promise(res => setTimeout(res, 1800));
          const job = await _authFetch('/api/intel/calendar/job?id=' + encodeURIComponent(startRes.job_id));
          if (btn && job.stage) btn.textContent = `${job.progress || 10}% · ${job.stage}`;
          if (job.status === 'done') { finalRes = job; break; }
          if (job.status === 'error') throw new Error(job.error || 'Calendar generation failed');
        }
      }
      if (!finalRes.calendar) throw new Error('Timed out waiting for calendar generation');
      INTEL.activeCalendar = finalRes.calendar;
      INTEL.calendars = finalRes.calendars || INTEL.calendars;
      renderCalendarScreen();
      toast('Content Calendar generated & saved ✓');
    } catch (e) {
      toast('Calendar generation error: ' + e.message);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '✨ Generate Calendar'; }
    }
  };

  window._exportCalendar = function (fmt) {
    const cid = INTEL.activeCalendar?.id || '';
    fetch('/api/intel/calendar/export?format=' + encodeURIComponent(fmt) + '&id=' + encodeURIComponent(cid), {
      headers: { Authorization: 'Bearer ' + API.token },
    }).then(r => r.blob()).then(blob => {
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `brandpilot_calendar.${fmt}`;
      a.click();
    }).catch(e => toast('Export failed: ' + e.message));
  };

  window._onEntryDragStart = function (ev, eid) { INTEL.dragEntryId = eid; ev.dataTransfer.effectAllowed = 'move'; };
  window._onEntryDrop = async function (ev, targetDate) {
    ev.preventDefault();
    const eid = INTEL.dragEntryId; INTEL.dragEntryId = null;
    if (!eid || !targetDate) return;
    try {
      const r = await _authFetch('/api/intel/calendar/entry/action', {
        method: 'POST',
        body: JSON.stringify({ entry_id: eid, action: 'move_date', payload: { publish_date: targetDate } }),
      });
      const entries = INTEL.activeCalendar?.entries || [];
      const i = entries.findIndex(x => x.id === eid);
      if (i >= 0 && r.entry) entries[i] = r.entry;
      renderCalendarScreen();
      toast('Moved entry to ' + targetDate + ' ✓');
    } catch (e) { toast('Move failed: ' + e.message); }
  };

  window.openCalEntryModal = function (eid) {
    const entries = INTEL.activeCalendar?.entries || [];
    const e = entries.find(x => x.id === eid);
    if (!e) return;
    const st = e.strategy || {}, hk = e.hooks || {}, ex = e.execution || {}, pb = e.publishing || {};
    const vid = ex.video || {}, car = ex.carousel || {}, stat = ex.static_post || {}, sto = ex.stories || {};
    const plats = e.platform_adaptations || {};

    const body = `
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:14px;padding-bottom:12px;border-bottom:1px solid var(--border)">
        <span class="chip chip-blue">Day ${e.day_number} · ${esc(e.publish_date)}</span>
        <select class="inp" style="width:auto;padding:5px 24px 5px 10px;font-size:12px" onchange="window._entryAction('${escA(eid)}','set_status',{status:this.value})">
          ${['Planned', 'In Production', 'Ready for Review', 'Approved', 'Published'].map(s => `<option ${e.status === s ? 'selected' : ''}>${s}</option>`).join('')}
        </select>
        <button class="btn btn-ghost btn-sm" onclick="window._entryAction('${escA(eid)}','toggle_lock',{})">${e.locked ? '🔓 Unlock' : '🔒 Lock Entry'}</button>
        <button class="btn btn-ghost btn-sm" onclick="window._entryAction('${escA(eid)}','regenerate_hooks',{})">🪝 Regen Hooks</button>
        <button class="btn btn-ghost btn-sm" onclick="window._entryAction('${escA(eid)}','regenerate_captions',{})">✍️ Regen Captions</button>
        <button class="btn btn-ghost btn-sm" onclick="window._entryAction('${escA(eid)}','replace_idea',{})">🔀 Replace Idea</button>
        <button class="btn btn-ghost btn-sm" onclick="window._entryAction('${escA(eid)}','duplicate',{})">📋 Duplicate</button>
      </div>
      <div class="mgrid">
        <div class="full"><label class="lbl">Content Title (${esc(st.content_pillar || '')} · Trend: ${esc(st.relevant_trend || '')} [${esc(st.trend_source || '')}])</label>
          <input class="inp" id="ceTitle" value="${escA(st.content_title || '')}"></div>
        <div class="full"><label class="lbl">Main Concept &amp; Strategic Reason</label>
          <textarea class="inp" id="ceConcept" rows="2">${esc(st.main_content_concept || '')}</textarea>
          <div style="font-size:11.5px;color:var(--ink2);margin-top:4px">Objective: <b>${esc(st.strategic_objective || '')}</b> · Why now: ${esc(st.reason_for_topic || '')}</div>
        </div>
        <div class="full"><label class="lbl">Hooks (Primary + 2 Alternates)</label>
          <input class="inp" id="ceHook1" value="${escA(hk.primary_hook || '')}" style="margin-bottom:6px">
          <div class="grid2" style="gap:8px">
            <input class="inp" id="ceHook2" value="${escA(hk.alt_hook_1 || '')}">
            <input class="inp" id="ceHook3" value="${escA(hk.alt_hook_2 || '')}">
          </div>
          <div style="font-size:11.5px;color:var(--ink2);margin-top:5px">First 3s: ${esc(hk.first_3_sec_strategy || '')} · Visual Opening: ${esc(hk.visual_opening || '')}</div>
        </div>
        <div class="full">
          <div class="deal-tabs" style="margin-bottom:10px">
            <button class="on" onclick="window._ceSwitchTab(this,'video')">🎬 Video Script</button>
            <button onclick="window._ceSwitchTab(this,'carousel')">🖼️ Carousel Slides</button>
            <button onclick="window._ceSwitchTab(this,'static')">🖼️ Static Post</button>
            <button onclick="window._ceSwitchTab(this,'stories')">📱 Stories</button>
            <button onclick="window._ceSwitchTab(this,'platforms')">🌐 Platform Adaptations</button>
          </div>
          <div id="ceTab-video" class="ce-tab card card-p" style="background:var(--bg)">
            <div style="font-size:12.5px;margin-bottom:8px"><b>${esc(vid.video_title || '')}</b> (${esc(vid.recommended_duration || '35s')}) · Music: ${esc(vid.bgm_recommendation || pb.suggested_audio || '')}</div>
            ${(vid.scene_breakdown || []).map(sc => `<div style="padding:7px 0;border-top:1px solid var(--border);font-size:12px">
              <b>Scene ${sc.scene}:</b> ${esc(sc.dialogue_vo || '')}<br>
              <span style="color:var(--ink2)">Visual: ${esc(sc.visual_instruction || '')} · Cam: ${esc(sc.camera_angle || '')} · Text: "${esc(sc.on_screen_text || '')}" · B-roll: ${esc(sc.broll_suggestion || '')}</span>
            </div>`).join('')}
          </div>
          <div id="ceTab-carousel" class="ce-tab card card-p" style="display:none;background:var(--bg);font-size:12.5px">
            ${(car.slides || []).map(s => `<div style="padding:4px 0">• ${esc(s)}</div>`).join('')}
            <div style="margin-top:6px;color:var(--ink2)">Design: ${esc(car.visual_design_direction || '')}</div>
          </div>
          <div id="ceTab-static" class="ce-tab card card-p" style="display:none;background:var(--bg);font-size:12.5px">
            <b>${esc(stat.headline || '')}</b><p style="margin:6px 0">${esc(stat.supporting_copy || '')}</p>
            <div style="color:var(--ink2)">Concept: ${esc(stat.creative_concept || '')} · Visual: ${esc(stat.visual_direction || '')}</div>
          </div>
          <div id="ceTab-stories" class="ce-tab card card-p" style="display:none;background:var(--bg);font-size:12.5px">
            ${(sto.story_sequence || []).map(s => `<div style="padding:4px 0">• ${esc(s)}</div>`).join('')}
            <div style="margin-top:6px">Poll: <b>${esc(sto.interactive_poll_or_question || '')}</b> · CTA: ${esc(sto.final_cta || '')}</div>
          </div>
          <div id="ceTab-platforms" class="ce-tab card card-p" style="display:none;background:var(--bg);font-size:12.5px">
            ${Object.entries(plats).map(([k, v]) => `<div style="padding:5px 0;border-bottom:1px solid var(--border)"><b>${esc(k)}</b> (${esc(v.format || '')}): ${esc(v.angle || '')}</div>`).join('')}
          </div>
        </div>
        <div class="full"><label class="lbl">Ready-to-Publish Caption</label><textarea class="inp" id="ceCaption" rows="3">${esc(pb.caption || '')}</textarea></div>
        <div><label class="lbl">CTA</label><input class="inp" id="ceCta" value="${escA(pb.cta || '')}"></div>
        <div><label class="lbl">Best Posting Time</label><input class="inp" id="cePostTime" value="${escA(pb.best_posting_time || '')}"></div>
        <div class="full"><label class="lbl">Hashtags, SEO Keywords &amp; Audio</label>
          <div style="font-size:12px;color:var(--ink2)">${esc((pb.hashtags || []).join(' '))} · Keywords: ${esc((pb.seo_keywords || []).join(', '))}</div>
          <div style="font-size:12px;color:var(--blue);margin-top:4px">🎵 Audio: ${esc(pb.suggested_audio || '')}</div>
        </div>
      </div>`;

    const foot = `
      <button class="btn btn-blue btn-sm" style="margin-right:auto" onclick="window._sendCalEntryToVideo('${escA(eid)}')">🎬 Produce in Video Studio</button>
      <button class="btn btn-ghost btn-sm" onclick="window._entryAction('${escA(eid)}','regenerate_day',{})">↻ Regenerate Full Day</button>
      <button class="btn btn-primary btn-sm" onclick="window._saveCalEntryEdits('${escA(eid)}')">💾 Save Entry</button>`;
    openModal(`Day ${e.day_number} · ${st.content_title || ''}`, body, foot);
  };

  window._ceSwitchTab = function (btn, tab) {
    btn.parentElement.querySelectorAll('button').forEach(b => b.classList.remove('on'));
    btn.classList.add('on');
    document.querySelectorAll('.ce-tab').forEach(x => { x.style.display = 'none'; });
    const t = $('ceTab-' + tab); if (t) t.style.display = 'block';
  };

  window._saveCalEntryEdits = async function (eid) {
    const entries = INTEL.activeCalendar?.entries || [];
    const e = entries.find(x => x.id === eid); if (!e) return;
    e.strategy.content_title = $('ceTitle').value.trim();
    e.strategy.main_content_concept = $('ceConcept').value.trim();
    e.hooks.primary_hook = $('ceHook1').value.trim();
    e.hooks.alt_hook_1 = $('ceHook2').value.trim();
    e.hooks.alt_hook_2 = $('ceHook3').value.trim();
    e.publishing.caption = $('ceCaption').value.trim();
    e.publishing.cta = $('ceCta').value.trim();
    e.publishing.best_posting_time = $('cePostTime').value.trim();
    try {
      const r = await _authFetch('/api/intel/calendar/entry', { method: 'PATCH', body: JSON.stringify(e) });
      const idx = entries.findIndex(x => x.id === eid);
      if (idx >= 0 && r.entry) entries[idx] = r.entry;
      closeModal(); renderCalendarScreen(); toast('Calendar entry saved ✓');
    } catch (err) { toast('Save failed: ' + err.message); }
  };

  window._entryAction = async function (eid, action, payload) {
    const p = _activeProfile() || {};
    toast('Applying action: ' + action + '…');
    try {
      const r = await _authFetch('/api/intel/calendar/entry/action', {
        method: 'POST',
        body: JSON.stringify({ entry_id: eid, profile_id: p.id, action, payload }),
      });
      const entries = INTEL.activeCalendar?.entries || [];
      if (action === 'duplicate' && r.entry) {
        entries.push(r.entry);
      } else {
        const idx = entries.findIndex(x => x.id === eid);
        if (idx >= 0 && r.entry) entries[idx] = r.entry;
      }
      renderCalendarScreen();
      window.openCalEntryModal(r.entry?.id || eid);
      toast('Updated ✓');
    } catch (err) { toast(err.message); }
  };

  window._sendCalEntryToVideo = function (eid) {
    const e = (INTEL.activeCalendar?.entries || []).find(x => x.id === eid);
    if (!e) return;
    const p = _activeProfile() || {};
    const vid = e.execution?.video || {};
    const spoken = [e.hooks?.primary_hook, ...(vid.scene_breakdown || []).map(s => s.dialogue_vo), vid.cta].filter(Boolean).join('\n\n');
    closeModal();
    sendToVideoStudio({
      title: e.strategy?.content_title || 'Calendar Reel',
      brief: spoken,
      audience: `${p.niche || p.genre || 'Creators'} (${p.target_country || 'India'})`,
      language: (p.preferred_language || 'hinglish').toLowerCase().includes('hinglish') ? 'hinglish' : 'english-in',
      platform: (e.primary_platform || '').toLowerCase().includes('youtube') ? 'youtube_shorts' : 'instagram_reels',
      length: '30',
      skill_id: 'creator_editing_os',
      caption_style: 'stack',
    });
  };

  /* =========================================================================
   * MODULE 2: LIVE TRENDING AUDIO & MUSIC DISCOVERY
   * ========================================================================= */
  window.loadAudioModule = async function (force) {
    const host = $('audioRoot');
    if (!host) return;
    await ensureIntelBoot();
    if (!host.dataset.rendered) {
      _renderAudioShell(host);
      host.dataset.rendered = '1';
    }
    const listBox = $('audioCardsList');
    if (listBox) listBox.innerHTML = _skeletonCards(3, 'Fetching live charting audio & previews…');
    const p = _activeProfile() || {};
    try {
      const res = await _authFetch('/api/intel/audio/discover', {
        method: 'POST',
        body: JSON.stringify({
          profile_id: p.id,
          platform: $('auPlatform')?.value || 'Both',
          country: $('auCountry')?.value || p.target_country || 'India',
          region: $('auRegion')?.value || p.region || '',
          genre: $('auGenre')?.value || p.genre || 'Entertainment',
          language: $('auLang')?.value || p.preferred_language || 'Hindi',
          time_range: $('auTime')?.value || '7d',
          top_n: Number($('auTopN')?.value || 20),
          trend_status: $('auStatus')?.value || 'All',
          force_refresh: Boolean(force),
        }),
      });
      INTEL.audioData = res;
      INTEL.audioList = res.tracks || [];
      _renderAudioResults();
    } catch (e) {
      if (listBox) listBox.innerHTML = `<div class="card card-p">${errRetry('loadAudioModule', e.message)}</div>`;
    }
  };

  function _renderAudioShell(host) {
    const p = _activeProfile() || {};
    host.innerHTML = `
      <div class="card card-p" style="margin-bottom:16px">
        <div class="intel-filter-grid">
          <div><label class="lbl">Platform</label><select class="inp" id="auPlatform"><option>Both</option><option>Instagram Reels</option><option>YouTube Shorts</option></select></div>
          <div><label class="lbl">Country</label><select class="inp" id="auCountry">${_countryOptions(p.target_country || 'India')}</select></div>
          <div><label class="lbl">Region / City</label><input class="inp" id="auRegion" value="${escA(p.region || '')}" placeholder="State / City"></div>
          <div><label class="lbl">Genre / Niche</label><select class="inp" id="auGenre">${_genreOptions(p.genre || 'Entertainment')}</select></div>
          <div><label class="lbl">Language</label><select class="inp" id="auLang">${_langOptions(p.preferred_language || 'Hindi')}</select></div>
          <div><label class="lbl">Time Range</label><select class="inp" id="auTime"><option value="24h">Last 24h</option><option value="7d" selected>Last 7 days</option><option value="30d">Last 30 days</option></select></div>
          <div><label class="lbl">Top Ranking</label><select class="inp" id="auTopN"><option value="10">Top 10</option><option value="20" selected>Top 20</option><option value="50">Top 50</option></select></div>
          <div><label class="lbl">Trend Status</label><select class="inp" id="auStatus"><option>All</option><option>Emerging</option><option>Rising</option><option>Viral</option><option>Peak</option><option>Declining</option></select></div>
          <div><button class="btn btn-primary btn-sm" style="width:100%;justify-content:center" onclick="window.loadAudioModule(true)">Discover Audio</button></div>
        </div>
        <div style="margin-top:10px;display:flex;gap:10px;flex-wrap:wrap;align-items:center">
          <input class="inp" id="auSearch" style="max-width:260px;padding:6px 10px;font-size:12.5px" placeholder="Filter by title or artist..." oninput="window._renderAudioResultsPublic()">
          <select class="inp" id="auSort" style="width:auto;padding:6px 26px 6px 10px;font-size:12.5px" onchange="window._renderAudioResultsPublic()">
            <option value="rank">Sort: Chart Rank</option>
            <option value="title">Sort: Title A-Z</option>
          </select>
        </div>
      </div>
      <div id="audioLimitsBox"></div>
      <div id="audioCardsList"></div>`;
  }

  function _renderAudioResults() {
    const res = INTEL.audioData || {};
    const limEl = $('audioLimitsBox'), box = $('audioCardsList');
    if (!box) return;
    if (limEl) {
      limEl.innerHTML = (res.limitations || []).map(l => `<div class="priv-note"><span>🎵</span><span><b>Transparency:</b> ${esc(l)}</span></div>`).join('');
    }
    const q = ($('auSearch')?.value || '').trim().toLowerCase();
    const sortBy = $('auSort')?.value || 'rank';
    let rows = [...(INTEL.audioList || [])];
    if (q) rows = rows.filter(t => `${t.title} ${t.artist}`.toLowerCase().includes(q));
    if (sortBy === 'title') rows.sort((a, b) => (a.title || '').localeCompare(b.title || ''));
    if (!rows.length) {
      box.innerHTML = '<div class="card card-p" style="text-align:center;color:var(--ink2)">No audio tracks matched your filter. Try changing status to "All" or broadening language.</div>';
      return;
    }
    box.innerHTML = `<div class="grid2">${rows.map((t, idx) => `<div class="card card-p" style="display:flex;flex-direction:column;gap:10px">
      <div style="display:flex;gap:12px;align-items:center">
        ${t.artwork_url ? `<img src="${escA(t.artwork_url)}" style="width:62px;height:62px;border-radius:12px;object-fit:cover;flex:none">` : '<div style="width:62px;height:62px;border-radius:12px;background:var(--surface2);display:grid;place-items:center;font-size:22px;flex:none">🎵</div>'}
        <div style="flex:1;min-width:0">
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:4px">
            <span class="chip chip-blue">#${t.ranking}</span>
            <span class="chip ${_badgeColor(t.lifecycle)}">${esc(t.lifecycle)}</span>
            <span class="chip chip-gray">${esc(t.language)} · ${esc(t.country)}</span>
          </div>
          <div style="font-weight:700;font-size:14.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(t.title)}</div>
          <div style="font-size:12.5px;color:var(--ink2)">${esc(t.artist)} · ${esc(t.ranking_label || t.source)}</div>
        </div>
      </div>
      <div style="font-size:12px;color:var(--ink2);line-height:1.5">
        <b>Signal:</b> ${esc(t.popularity_growth || '')} · <b>Usage:</b> ${t.usage_count != null ? Number(t.usage_count).toLocaleString() : 'Not exposed publicly'}<br>
        <span class="mono" style="font-size:10.5px;color:var(--ink3)">Source: ${esc(t.source)} · Updated: ${new Date(t.last_updated_at).toLocaleDateString()}</span>
      </div>
      ${t.preview_url ? `<audio controls preload="none" src="${escA(t.preview_url)}" style="width:100%;height:34px"></audio>` : `<div style="font-size:11.5px;color:var(--ink3)">Audio preview unavailable — open original track link below</div>`}
      <div style="display:flex;gap:6px;flex-wrap:wrap;padding-top:6px;border-top:1px solid var(--border)">
        <button class="btn btn-primary btn-sm" onclick="window._analyzeAudioIdx(${idx})">✨ AI Insights</button>
        <button class="btn btn-ghost btn-sm" onclick="window._attachAudioToCalendar(${idx})">📅 Add to Calendar</button>
        <button class="btn btn-ghost btn-sm" onclick="window._genIdeaFromAudio(${idx})">🎬 Script Idea</button>
        <button class="btn btn-ghost btn-sm" onclick="window._saveIntelItem('audio','${escA(t.id)}',${idx})">💾 Save</button>
        ${t.original_url ? `<a class="btn btn-ghost btn-sm" style="text-decoration:none" href="${escA(t.original_url)}" target="_blank" rel="noopener">Original ↗</a>` : ''}
      </div>
    </div>`).join('')}</div>`;
  }
  window._renderAudioResultsPublic = _renderAudioResults;

  window._analyzeAudioIdx = async function (idx) {
    const t = INTEL.audioList[idx]; if (!t) return;
    openModal(`🎵 ${t.title} — AI Audio Intelligence`, spin('Analyzing fit for your account & Reels/Shorts concepts…'), '');
    try {
      const r = await _authFetch('/api/intel/audio/analyze', { method: 'POST', body: JSON.stringify({ profile_id: INTEL.activeProfileId, audio: t }) });
      const ins = r.insights || {};
      $('modalBody').innerHTML = `
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px">
          <span class="chip ${ins.fits_account !== false ? 'chip-green' : 'chip-amber'}">${ins.fits_account !== false ? '✓ Fits Your Account' : '⚠ Optional Fit'}</span>
          <span class="chip chip-blue">${esc(t.source)}</span>
        </div>
        <div style="font-size:13.5px;line-height:1.65">
          <p><b>Why Trending:</b> ${esc(ins.why_trending || '')}</p>
          <p style="margin-top:8px"><b>Account Fit:</b> ${esc(ins.fit_reason || '')}</p>
          <p style="margin-top:8px"><b>Best Formats:</b> ${(ins.best_formats || []).map(esc).join(' · ')}</p>
          <p style="margin-top:8px"><b>Instagram Reels Ideas:</b><br>${(ins.reel_ideas || []).map(x => '• ' + esc(x)).join('<br>')}</p>
          <p style="margin-top:8px"><b>YouTube Shorts Ideas:</b><br>${(ins.shorts_ideas || []).map(x => '• ' + esc(x)).join('<br>')}</p>
          <p style="margin-top:8px;color:var(--amber)"><b>Licensing Considerations:</b> ${esc(ins.licensing_considerations || ins.licensing_note || '')}</p>
        </div>`;
      $('modalFoot').innerHTML = `<button class="btn btn-ghost btn-sm" onclick="window._attachAudioToCalendar(${idx})">📅 Add to Calendar</button><button class="btn btn-primary btn-sm" onclick="closeModal()">Done</button>`;
    } catch (e) { $('modalBody').innerHTML = `<span style="color:var(--red)">${esc(e.message)}</span>`; }
  };

  window._attachAudioToCalendar = async function (idx) {
    const t = INTEL.audioList[idx]; if (!t) return;
    if (!INTEL.activeCalendar || !(INTEL.activeCalendar.entries || []).length) {
      await ensureIntelBoot();
      const calRes = await _authFetch('/api/intel/calendar').catch(() => ({}));
      INTEL.activeCalendar = calRes.calendar || null;
    }
    const entries = INTEL.activeCalendar?.entries || [];
    if (!entries.length) {
      toast('Generate a Content Calendar first to attach this audio!');
      go('calendar');
      return;
    }
    const selHtml = entries.slice(0, 30).map(e => `<option value="${escA(e.id)}">Day ${e.day_number} (${esc(e.publish_date)}) — ${esc(e.strategy?.content_title || '')}</option>`).join('');
    openModal('📅 Attach Audio to Calendar Entry',
      `<label class="lbl">Track: ${esc(t.title)} — ${esc(t.artist)}</label><select class="inp" id="attAuEntrySel">${selHtml}</select>`,
      `<button class="btn btn-primary btn-sm" onclick="window._confirmAttachAudio(${idx})">Attach Audio ✓</button>`
    );
  };
  window._confirmAttachAudio = async function (idx) {
    const t = INTEL.audioList[idx], eid = $('attAuEntrySel')?.value;
    if (!t || !eid) return;
    await _authFetch('/api/intel/calendar/entry/action', { method: 'POST', body: JSON.stringify({ entry_id: eid, action: 'attach_audio', payload: { audio: t } }) });
    closeModal(); toast('Audio attached to calendar entry ✓');
  };
  window._genIdeaFromAudio = function (idx) {
    const t = INTEL.audioList[idx]; if (!t) return;
    go('studio');
    $('topicInp').value = `Short-form Reel using trending sound "${t.title}" (${t.artist}) tailored to ${(_activeProfile()?.niche || S.creator.niche)}`;
    $('topicInp').focus();
  };

  /* =========================================================================
   * MODULE 3: TRENDING REELS & SHORTS DISCOVERY + AI DEEP VIDEO ANALYSIS
   * ========================================================================= */
  window.loadReelsModule = async function (force) {
    const host = $('reelsRoot');
    if (!host) return;
    await ensureIntelBoot();
    if (!host.dataset.rendered) {
      _renderReelsShell(host);
      host.dataset.rendered = '1';
    }
    const listBox = $('reelsCardsList');
    if (listBox) listBox.innerHTML = _skeletonCards(3, 'Discovering trending short-form videos & verified metrics…');
    const p = _activeProfile() || {};
    try {
      const res = await _authFetch('/api/intel/videos/discover', {
        method: 'POST',
        body: JSON.stringify({
          profile_id: p.id,
          platform: $('vidPlatform')?.value || 'Both',
          country: $('vidCountry')?.value || p.target_country || 'India',
          region: $('vidRegion')?.value || p.region || '',
          genre: $('vidGenre')?.value || p.genre || 'Technology',
          sub_niche: $('vidSubNiche')?.value || p.sub_niche || p.niche || '',
          language: $('vidLang')?.value || p.preferred_language || 'Hinglish',
          time_range: $('vidTime')?.value || '7d',
          creator_size: $('vidCreatorSize')?.value || 'all',
          max_duration_sec: Number($('vidDuration')?.value || 90),
          trend_status: $('vidStatus')?.value || 'All',
          top_n: Number($('vidTopN')?.value || 20),
          force_refresh: Boolean(force),
        }),
      });
      INTEL.videoData = res;
      INTEL.videoList = res.videos || [];
      _renderReelsResults();
    } catch (e) {
      if (listBox) listBox.innerHTML = `<div class="card card-p">${errRetry('loadReelsModule', e.message)}</div>`;
    }
  };

  function _renderReelsShell(host) {
    const p = _activeProfile() || {};
    host.innerHTML = `
      <div class="card card-p" style="margin-bottom:16px">
        <div class="intel-filter-grid">
          <div><label class="lbl">Platform</label><select class="inp" id="vidPlatform"><option>Both</option><option>YouTube Shorts</option><option>Instagram Reels</option></select></div>
          <div><label class="lbl">Country</label><select class="inp" id="vidCountry">${_countryOptions(p.target_country || 'India')}</select></div>
          <div><label class="lbl">Region / City</label><input class="inp" id="vidRegion" value="${escA(p.region || '')}" placeholder="State / City"></div>
          <div><label class="lbl">Genre</label><select class="inp" id="vidGenre">${_genreOptions(p.genre || 'Technology')}</select></div>
          <div><label class="lbl">Sub-Niche</label><input class="inp" id="vidSubNiche" value="${escA(p.sub_niche || p.niche || '')}" placeholder="e.g. AI Tools"></div>
          <div><label class="lbl">Language</label><select class="inp" id="vidLang">${_langOptions(p.preferred_language || 'Hinglish')}</select></div>
          <div><label class="lbl">Time Range</label><select class="inp" id="vidTime"><option value="24h">Last 24h</option><option value="7d" selected>Last 7 days</option><option value="30d">Last 30 days</option></select></div>
          <div><label class="lbl">Creator Size</label><select class="inp" id="vidCreatorSize"><option value="all">All Creators</option><option value="small">Small (&lt;50K)</option><option value="medium">Medium (50K–500K)</option><option value="large">Large (&gt;500K)</option></select></div>
          <div><label class="lbl">Duration Cap</label><select class="inp" id="vidDuration"><option value="60">&le; 60s</option><option value="90" selected>&le; 90s</option><option value="180">&le; 3 min</option></select></div>
          <div><label class="lbl">Top Results</label><select class="inp" id="vidTopN"><option value="10">Top 10</option><option value="20" selected>Top 20</option><option value="50">Top 50</option></select></div>
          <div><button class="btn btn-primary btn-sm" style="width:100%;justify-content:center" onclick="window.loadReelsModule(true)">Find Trending Videos</button></div>
        </div>
        <div style="margin-top:10px;display:flex;gap:10px;flex-wrap:wrap;align-items:center">
          <input class="inp" id="vidSearch" style="max-width:260px;padding:6px 10px;font-size:12.5px" placeholder="Search title or creator..." oninput="window._renderReelsResultsPublic()">
          <select class="inp" id="vidStatus" style="width:auto;padding:6px 26px 6px 10px;font-size:12.5px" onchange="window.loadReelsModule(false)"><option value="All">Lifecycle: All</option><option>Emerging</option><option>Rising</option><option>Viral</option></select>
          <select class="inp" id="vidSort" style="width:auto;padding:6px 26px 6px 10px;font-size:12.5px" onchange="window._renderReelsResultsPublic()"><option value="rank">Sort: Discovery Rank</option><option value="views">Sort: Verified Views</option></select>
        </div>
      </div>
      <div id="reelsLimitsBox"></div>
      <div id="reelsCardsList"></div>`;
  }

  function _renderReelsResults() {
    const res = INTEL.videoData || {};
    const limEl = $('reelsLimitsBox'), box = $('reelsCardsList');
    if (!box) return;
    if (limEl) {
      const connPlats = Array.isArray(res.connected_platforms) ? res.connected_platforms : [];
      const btnLbl = connPlats.length ? `✅ Connected (${connPlats.join(', ').toUpperCase()}) · Manage Socials` : '🔗 Connect via Composio';
      limEl.innerHTML = (res.limitations || []).map(l => `<div class="priv-note"><span>📡</span><span style="flex:1"><b>Data Scope:</b> ${esc(l)}</span><button class="btn btn-ghost btn-sm" style="flex:none" onclick="go('instagram')">${btnLbl}</button></div>`).join('');
    }
    const q = ($('vidSearch')?.value || '').trim().toLowerCase();
    const sortBy = $('vidSort')?.value || 'rank';
    let rows = [...(INTEL.videoList || [])];
    if (q) rows = rows.filter(v => `${v.title} ${v.creator_name}`.toLowerCase().includes(q));
    if (sortBy === 'views') rows.sort((a, b) => (b.views || 0) - (a.views || 0));
    if (!rows.length) {
      box.innerHTML = '<div class="card card-p" style="text-align:center;color:var(--ink2)">No short videos found for these exact filters. Try setting Creator Size = "All Creators" or widening Duration Cap.</div>';
      return;
    }
    box.innerHTML = `<div class="grid3">${rows.map((v, idx) => `<div class="card" style="overflow:hidden;display:flex;flex-direction:column">
      <div style="position:relative;aspect-ratio:16/9;background:#111">
        ${v.thumbnail_url ? `<img src="${escA(v.thumbnail_url)}" style="width:100%;height:100%;object-fit:cover">` : ''}
        <span class="chip" style="position:absolute;top:8px;left:8px;background:rgba(17,19,24,.82);color:#fff">#${v.ranking} · ${esc(v.platform)}</span>
        <span class="chip" style="position:absolute;bottom:8px;right:8px;background:rgba(17,19,24,.82);color:#fff">${v.duration_sec ? v.duration_sec + 's' : 'Short'}</span>
      </div>
      <div style="padding:14px;display:flex;flex-direction:column;gap:8px;flex:1">
        <div style="font-weight:700;font-size:13.5px;line-height:1.35">${esc(v.title)}</div>
        <div style="font-size:12px;color:var(--ink2)">
          ${v.creator_url ? `<a href="${escA(v.creator_url)}" target="_blank" rel="noopener" style="color:var(--blue);font-weight:600;text-decoration:none">${esc(v.creator_name || 'Creator')} ↗</a>` : esc(v.creator_name || '')}
          · <span class="chip ${_badgeColor(v.lifecycle)}" style="font-size:9.5px;padding:1px 6px">${esc(v.lifecycle)}</span>
        </div>
        <div class="mono" style="font-size:11px;color:var(--ink2);display:flex;gap:8px;flex-wrap:wrap">
          <span>👁 ${v.views != null ? Number(v.views).toLocaleString() : 'N/A'}</span>
          <span>❤️ ${v.likes != null ? Number(v.likes).toLocaleString() : 'Open Analyze'}</span>
          ${v.engagement_rate != null ? `<span>ER ${v.engagement_rate}%</span>` : ''}
        </div>
        <div style="font-size:12px;color:var(--ink2);line-height:1.45;flex:1">${esc(v.reason || '')}</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;padding-top:8px;border-top:1px solid var(--border)">
          <button class="btn btn-primary btn-sm" onclick="window._openVideoAnalysis(${idx})">🔍 Analyze &amp; Recreate</button>
          <button class="btn btn-ghost btn-sm" onclick="window._saveIntelItem('video','${escA(v.id)}',${idx})">💾 Save</button>
          <a class="btn btn-ghost btn-sm" style="text-decoration:none" href="${escA(v.original_url)}" target="_blank" rel="noopener">Watch ↗</a>
        </div>
      </div>
    </div>`).join('')}</div>`;
  }
  window._renderReelsResultsPublic = _renderReelsResults;

  window._openVideoAnalysis = async function (idx, recreate) {
    const v = INTEL.videoList[idx]; if (!v) return;
    openModal(`🔍 AI Video Analysis — ${v.title.slice(0, 55)}`, _skeletonCards(2, recreate ? 'Generating 100% original concept & script for your account…' : 'Extracting verified engagement stats + Hook/Storytelling/Editing/Audio breakdown…'), '');
    try {
      const r = await _authFetch(recreate ? '/api/intel/videos/recreate' : '/api/intel/videos/analyze', {
        method: 'POST',
        body: JSON.stringify({ profile_id: INTEL.activeProfileId, video: v, recreate: Boolean(recreate) }),
      });
      const mv = r.video || v, a = r.analysis || {}, rec = r.recreation || {};
      const hk = a.hook_analysis || {}, st = a.storytelling_analysis || {}, ed = a.editing_analysis || {}, au = a.audio_analysis || {}, eg = a.engagement_analysis || {};
      const sec = (title, obj) => `<div class="card card-p" style="background:var(--bg)"><b style="font-size:13px">${title}</b><div style="font-size:12px;color:var(--ink2);margin-top:6px;line-height:1.55">${Object.entries(obj).map(([k, val]) => `<div><b>${esc(k.replace(/_/g, ' '))}:</b> ${esc(val)}</div>`).join('')}</div></div>`;

      let html = `
        <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:14px;padding-bottom:12px;border-bottom:1px solid var(--border)">
          <span class="chip chip-blue">Views: ${mv.views != null ? Number(mv.views).toLocaleString() : 'N/A'}</span>
          <span class="chip chip-green">Likes: ${mv.likes != null ? Number(mv.likes).toLocaleString() : 'N/A'}</span>
          <span class="chip chip-gray">Comments: ${mv.comments != null ? Number(mv.comments).toLocaleString() : 'N/A'}</span>
          ${mv.engagement_rate != null ? `<span class="chip chip-amber">Engagement Rate: ${mv.engagement_rate}%</span>` : ''}
          <a href="${escA(mv.original_url)}" target="_blank" rel="noopener" style="margin-left:auto;font-size:12.5px;color:var(--blue);font-weight:600">Open Original Video ↗</a>
        </div>
        <div class="grid2" style="gap:12px">
          ${sec('🪝 Hook Analysis (First 1–3s)', hk)}
          ${sec('📖 Storytelling Analysis', st)}
          ${sec('✂️ Editing & Pacing Analysis', ed)}
          ${sec('🎵 Audio & Engagement Signals', { ...au, ...eg })}
        </div>`;

      if (rec && rec.new_concept) {
        html += `<div class="card card-p" style="margin-top:14px;border-color:var(--blue);background:var(--blue-soft)">
          <b style="font-size:14px;color:var(--blue)">✨ Original Recreation Strategy For Your Account</b>
          <div style="font-size:13px;margin-top:8px;line-height:1.6">
            <div><b>New Concept:</b> ${esc(rec.new_concept)}</div>
            <div style="margin-top:4px"><b>New Hook:</b> "${esc(rec.new_hook || '')}"</div>
            <div style="margin-top:6px"><b>Original Script:</b><pre style="white-space:pre-wrap;font-family:var(--ui);background:var(--surface);padding:10px;border-radius:8px;margin-top:4px">${esc(rec.original_script || '')}</pre></div>
            <div style="margin-top:6px"><b>Editing &amp; Audio:</b> ${esc(rec.editing_instructions || '')} · 🎵 ${esc(rec.suggested_audio || '')}</div>
            <div style="margin-top:6px"><b>Caption &amp; CTA:</b> ${esc(rec.caption || '')} — <b>${esc(rec.cta || '')}</b></div>
          </div>
        </div>`;
        window._lastRecreationPayload = { title: rec.new_concept, script: `${rec.new_hook}\n\n${rec.original_script}\n\n${rec.cta}` };
      }

      $('modalBody').innerHTML = html;
      $('modalFoot').innerHTML = `
        <button class="btn btn-primary btn-sm" onclick="window._openVideoAnalysis(${idx}, true)">✨ Create Similar Content For My Account</button>
        ${rec && rec.new_concept ? `<button class="btn btn-blue btn-sm" onclick="window._sendRecreationToStudio()">🎬 Send to Video Studio</button>` : ''}
        <button class="btn btn-ghost btn-sm" onclick="closeModal()">Close</button>`;
    } catch (e) { $('modalBody').innerHTML = `<span style="color:var(--red)">${esc(e.message)}</span>`; }
  };

  window._sendRecreationToStudio = function () {
    const rec = window._lastRecreationPayload; if (!rec) return;
    const p = _activeProfile() || {};
    closeModal();
    sendToVideoStudio({
      title: rec.title,
      brief: rec.script,
      audience: `${p.niche || p.genre || 'Creators'} (${p.target_country || 'India'})`,
      language: (p.preferred_language || 'hinglish').toLowerCase().includes('hinglish') ? 'hinglish' : 'english-in',
      platform: 'instagram_reels',
      length: '30',
      skill_id: 'creator_editing_os',
      caption_style: 'stack',
    });
  };

  /* =========================================================================
   * SAVED LIBRARY & PROVIDER STATUS MODALS
   * ========================================================================= */
  window._saveIntelItem = async function (type, id, idx) {
    let item = null;
    if (type === 'trend') item = (INTEL.trendsData?.trends || [])[idx];
    if (type === 'audio') item = INTEL.audioList[idx];
    if (type === 'video') item = INTEL.videoList[idx];
    if (!item) return;
    try {
      const r = await _authFetch('/api/intel/saved', {
        method: 'POST',
        body: JSON.stringify({ item_type: type, item_key: id || item.name || item.title, title: item.name || item.title, payload: item }),
      });
      INTEL.savedItems = r.items || [];
      toast(`Saved ${type} to Library ✓`);
    } catch (e) { toast('Save failed: ' + e.message); }
  };

  window.openSavedIntelModal = async function () {
    openModal('🗂️ Saved Trends, Audio & Video Library', spin('Loading saved library…'), '');
    const r = await _authFetch('/api/intel/saved').catch(() => ({ items: [], history: [] }));
    INTEL.savedItems = r.items || [];
    const itemsHtml = INTEL.savedItems.length ? INTEL.savedItems.map(it => `<div style="display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid var(--border);gap:8px">
      <div><span class="chip chip-blue">${esc(it.item_type)}</span> <b style="font-size:13px">${esc(it.title)}</b><div class="mono" style="font-size:10.5px;color:var(--ink3)">${new Date(it.created_at).toLocaleString()}</div></div>
      <button class="btn btn-ghost btn-sm" style="color:var(--red)" onclick="window._delSaved('${escA(it.id)}')">✕</button>
    </div>`).join('') : '<div style="color:var(--ink2);font-size:13px">No saved trends, audio, or videos yet.</div>';

    const histHtml = (r.history || []).slice(0, 8).map(h => `<div style="font-size:11.5px;padding:4px 0;color:var(--ink2)"><span class="chip chip-gray">${esc(h.module)}</span> ${esc(h.input_summary)} · <span class="mono">${h.latency_ms}ms</span></div>`).join('');
    $('modalBody').innerHTML = `${itemsHtml}${histHtml ? `<div class="sec-h" style="margin-top:18px">Recent Generation History</div>${histHtml}` : ''}`;
    $('modalFoot').innerHTML = '<button class="btn btn-primary btn-sm" onclick="closeModal()">Close</button>';
  };

  window._delSaved = async function (sid) {
    await _authFetch('/api/intel/saved?id=' + encodeURIComponent(sid), { method: 'DELETE' });
    window.openSavedIntelModal();
  };

  window.openProviderStatusModal = async function () {
    openModal('🔌 External Data Providers, API Usage & Scoring', spin('Checking provider configuration…'), '');
    const d = await fetch('/api/intel/providers').then(r => r.json()).catch(() => ({}));
    const liveHtml = (d.live_providers || []).map(p => `<div style="padding:6px 0;border-bottom:1px solid var(--border);font-size:12.5px"><b>${esc(p.name)}</b> <span class="chip chip-green">Active (Keyless)</span></div>`).join('');
    const optHtml = (d.optional_integrations || []).map(p => `<div style="padding:8px 0;border-bottom:1px solid var(--border);font-size:12.5px"><b>${esc(p.name)}</b> <span class="chip ${p.configured ? 'chip-green' : 'chip-amber'}">${p.configured ? 'Configured' : 'Missing Key'}</span><div style="color:var(--ink2);font-size:11.5px;margin-top:3px">Env: <code>${esc((p.env_vars || []).join(', '))}</code> — ${esc(p.impact)}</div></div>`).join('');
    $('modalBody').innerHTML = `<div class="sec-h" style="margin-top:0">Live Providers</div>${liveHtml}<div class="sec-h">Optional Credential-Gated APIs</div>${optHtml}`;
    $('modalFoot').innerHTML = '<button class="btn btn-primary btn-sm" onclick="closeModal()">Close</button>';
  };

  /* =========================================================================
   * INSTAGRAM INSIGHTS + COMPOSIO MULTI-USER SOCIAL CONNECT HUB
   * ========================================================================= */
  window.renderComposioSocialHub = async function (box, forceRefresh) {
    box.innerHTML = _skeletonCards(3, 'Loading Instagram Insights & connected social accounts…');
    const statusUrl = forceRefresh ? '/api/composio/status?refresh=1' : '/api/composio/status';
    const [stRes, insRes] = await Promise.all([
      _authFetch(statusUrl).catch(e => ({ _err: e.message, configured: false, toolkits: [] })),
      _authFetch('/api/instagram/insights').catch(e => ({ _err: e.message, connected: false, posts: [] })),
    ]);

    const st = stRes || { configured: false, toolkits: [] };
    const ins = insRes || { connected: false, posts: [] };
    const igTk = (st.toolkits || []).find(t => t.slug === 'instagram');
    let html = '';

    // 1) Token expired / invalid / permission error banner with Retry & Reconnect
    const igErr = ins.error || (igTk && igTk.error) || st._err || '';
    if (ins.tokenExpired || ins.needsReconnect || (igErr && (ins.connected || igTk?.connected))) {
      html += `<div class="priv-note" style="background:var(--red-soft);border-color:rgba(220,38,38,.35);color:var(--red);margin-bottom:16px">
        <span>⚠️</span>
        <span style="flex:1"><b>Instagram Connection Issue:</b> ${esc(igErr || 'Your Instagram access token has expired or permissions are incomplete.')}</span>
        <button class="btn btn-ghost btn-sm" onclick="window._composioSync ? window._composioSync('instagram') : igSync()">↻ Retry Sync</button>
        <button class="btn btn-primary btn-sm" onclick="${ins.source === 'direct_oauth' && ins.connectUrl ? `window.location.href='${escA(ins.connectUrl)}'` : `window._composioConnect('instagram')`}">Reconnect Instagram</button>
      </div>`;
    }

    // 2) Composio Setup Card or Active Banner
    if (!st.configured && !ins.directConfigured) {
      html += `<div class="card card-p" style="margin-bottom:16px;border-color:var(--amber);background:var(--amber-soft)">
        <b style="font-size:14.5px">🔑 Enable Multi-User Social OAuth via Composio</b>
        <p style="font-size:12.5px;color:var(--ink2);margin:6px 0 10px;line-height:1.55">
          Add your Composio Project API Key once on the server so <b>every user</b> can log into their own Instagram Business/Creator, YouTube, TikTok, LinkedIn &amp; X accounts directly for live A-to-Z insights &amp; discovery.
        </p>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <input class="inp mono" type="password" id="composioKeyInp" style="max-width:360px;background:#fff" placeholder="Paste ck_... (connect.composio.dev) or ak_... (platform.composio.dev)">
          <button class="btn btn-primary btn-sm" onclick="window._saveComposioKey()">Save &amp; Enable Composio ✓</button>
          <a href="https://connect.composio.dev" target="_blank" rel="noopener" style="font-size:12px;color:var(--blue);font-weight:600">Open Composio Connect ↗</a>
        </div>
      </div>`;
    } else if (st.configured) {
      html += `<div class="priv-note" style="background:var(--green-soft);border-color:rgba(15,157,88,.3);color:#0a6b3b">
        <span>✅</span><span><b>Composio OAuth Active:</b> Connected social accounts maintain isolated per-user tokens, real insights &amp; best posting windows.</span>
      </div>`;
    }

    // 3) Dedicated Instagram Insights Overview Section (Real Data Only — Graceful Unavailable Handling)
    const prof = ins.profile || {};
    const agg = ins.aggregated || {};
    const acctIns = ins.accountInsights || {};
    const igPosts = ins.posts || [];
    const fmtVal = (v, suffix = '') => (v === null || v === undefined || v === '')
      ? '<span style="color:var(--ink3);font-size:13px" title="Metric unavailable for this account/media scope">—</span>'
      : `${Number(v).toLocaleString('en-IN')}${suffix}`;

    html += `<div class="card card-p" style="margin-bottom:18px;border-color:rgba(37,99,235,.22)">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:14px">
        <div style="display:flex;align-items:center;gap:12px;min-width:0">
          ${prof.profile_picture_url ? `<img src="${escA(prof.profile_picture_url)}" style="width:48px;height:48px;border-radius:14px;object-fit:cover;flex:none">` : `<div class="ic-badge" style="width:48px;height:48px;border-radius:14px;background:var(--blue-soft);color:var(--blue);font-weight:800;font-size:16px">IG</div>`}
          <div style="min-width:0">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <b style="font-size:16px">${ins.connected ? ('@' + esc((ins.username || prof.username || 'instagram').replace(/^@/, ''))) : 'Instagram Insights'}</b>
              <span class="chip ${ins.connected && !ins.tokenExpired ? 'chip-green' : (ins.tokenExpired ? 'chip-red' : 'chip-gray')}">${ins.connected && !ins.tokenExpired ? 'Connected' : (ins.tokenExpired ? 'Token Expired' : 'Not Connected')}</span>
            </div>
            <div style="font-size:12px;color:var(--ink2);margin-top:3px">
              ${ins.connected
                ? `${esc(prof.account_type || 'Creator/Business')} ${prof.followers_count != null ? `· ${Number(prof.followers_count).toLocaleString('en-IN')} followers` : ''} ${ins.syncedAt ? `· Synced ${new Date(ins.syncedAt).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })}` : '· Not synced yet'}`
                : 'Connect your Instagram Business or Creator account to view real post & account insights.'}
            </div>
          </div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          ${ins.connected
            ? `<button class="btn btn-primary btn-sm" onclick="${ins.source === 'composio' ? "window._composioSync('instagram')" : 'igSync()'}">↻ Sync Insights</button>
               <button class="btn btn-ghost btn-sm" onclick="${ins.source === 'direct_oauth' && ins.connectUrl ? `window.location.href='${escA(ins.connectUrl)}'` : "window._composioConnect('instagram')"}">Reconnect</button>`
            : `<button class="btn btn-primary btn-sm" ${(!st.configured && !ins.directConfigured) ? 'disabled' : ''} onclick="${(!st.configured && ins.directConfigured && ins.connectUrl) ? `window.location.href='${escA(ins.connectUrl)}'` : "window._composioConnect('instagram')"}">Connect Instagram →</button>`}
        </div>
      </div>`;

    if (ins.connected) {
      const kpis = [
        ['Followers', fmtVal(prof.followers_count)],
        ['Total Reach (Synced)', fmtVal(acctIns.reach ?? agg.reach)],
        ['Total Views / Plays', fmtVal(agg.views)],
        ['Total Likes', fmtVal(agg.likes)],
        ['Saves + Shares', (agg.saved != null || agg.shares != null) ? fmtVal((agg.saved || 0) + (agg.shares || 0)) : fmtVal(null)],
        ['Avg Engagement Rate', agg.avg_engagement_rate != null ? `${agg.avg_engagement_rate}%` : fmtVal(null)],
      ];
      html += `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(135px,1fr));gap:10px;margin-bottom:10px">
        ${kpis.map(([lbl, val]) => `<div style="background:var(--bg);border:1px solid var(--border);border-radius:12px;padding:12px">
          <div style="font-size:11px;color:var(--ink3);font-weight:600;text-transform:uppercase;letter-spacing:.04em">${lbl}</div>
          <div class="mono" style="font-size:19px;font-weight:700;margin-top:4px;color:var(--ink)">${val}</div>
        </div>`).join('')}
      </div>`;
      if (prof.best_posting_window) {
        html += `<div class="mono" style="font-size:11.5px;color:var(--green);margin-top:4px">⏱ Best Posting Window: ${esc(prof.best_posting_window)}</div>`;
      }
      if (!igPosts.length) {
        html += `<div style="margin-top:12px;padding:18px;border-radius:12px;border:1px dashed var(--border2);background:var(--bg);text-align:center">
          <div style="font-weight:700;font-size:14px">No posts synced yet</div>
          <div style="font-size:12.5px;color:var(--ink2);margin:4px 0 12px">Click <b>Sync Insights</b> to fetch your latest 25 Instagram posts &amp; Reels performance directly from Meta.</div>
          <button class="btn btn-blue btn-sm" onclick="${ins.source === 'composio' ? "window._composioSync('instagram')" : 'igSync()'}">↻ Sync Instagram Insights Now</button>
        </div>`;
      } else if ((agg.unavailable_metrics || []).length) {
        html += `<div style="margin-top:8px;font-size:11.5px;color:var(--ink3)">Note: Some insight metrics (${esc((agg.unavailable_metrics || []).join(', '))}) returned unavailable from Meta Graph for certain posts (for example, media posted within 24h or standard personal/IG Login tokens without Facebook Page Insights).</div>`;
      }
    }
    html += `</div>`;

    const cards = (st.toolkits || []).map(tk => {
      const acctLabel = tk.account_label || (tk.slug === 'instagram' && tk.username ? '@' + tk.username.replace(/^@/, '') : (tk.slug === 'youtube' && tk.channel_title ? tk.channel_title : ''));
      const statsLine = tk.slug === 'instagram' && tk.username
        ? `<b>@${esc(tk.username.replace(/^@/, ''))}</b> · ${tk.followers != null ? Number(tk.followers).toLocaleString() + ' followers · ' : ''}${tk.post_count || 0} synced posts`
        : (tk.slug === 'youtube' && tk.channel_title
          ? `<b>${esc(tk.channel_title)}</b> · ${tk.subscribers != null ? Number(tk.subscribers).toLocaleString() + ' subs · ' : ''}${tk.video_count || 0} videos`
          : (acctLabel ? `<b>${esc(acctLabel)}</b> · ${tk.scope_note}` : tk.scope_note));
      const timingNote = tk.best_posting_window ? `<div class="mono" style="font-size:11px;color:var(--green);margin-top:4px">⏱ Best time: ${esc(tk.best_posting_window)}</div>` : '';
      const accts = Array.isArray(tk.accounts) ? tk.accounts : [];
      const labelsMap = (tk.account_labels && typeof tk.account_labels === 'object') ? tk.account_labels : {};
      const acctChooser = tk.connected && accts.length > 1
        ? `<div style="margin-top:6px"><label style="font-size:11px;color:var(--ink3);display:block;margin-bottom:2px">Active Connected Account (${accts.length} linked):</label><select class="inp" style="padding:4px 8px;font-size:11.5px;max-width:270px" onchange="window._composioSelectAccount('${escA(tk.slug)}', this.value)">${accts.map(a => `<option value="${escA(a)}" ${a === tk.selected_account ? 'selected' : ''}>${esc(labelsMap[a] ? `${labelsMap[a]} (${a})` : a)}</option>`).join('')}</select></div>`
        : (tk.connected && tk.selected_account ? `<div class="mono" style="font-size:11px;color:var(--ink3);margin-top:4px">Connection ID: ${esc(tk.selected_account)}</div>` : '');
      const chipText = tk.connected ? (acctLabel ? `Connected · ${esc(acctLabel)}` : 'Connected') : esc(tk.status || 'Not Connected');
      const errNote = tk.error ? `<div style="font-size:11.5px;color:var(--red);margin-top:4px">${esc(tk.error)}</div>` : '';
      return `<div class="card card-p" style="display:flex;flex-direction:column;gap:10px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <b style="font-size:14.5px">${tk.icon} ${esc(tk.name)}</b>
          <span class="chip ${tk.connected ? 'chip-green' : 'chip-gray'}">${chipText}</span>
        </div>
        <div style="font-size:12.5px;color:var(--ink2);line-height:1.5;flex:1">${statsLine}${timingNote}${acctChooser}${errNote}</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;padding-top:6px;border-top:1px solid var(--border)">
          ${!tk.connected
            ? `<button class="btn btn-primary btn-sm" ${!st.configured ? 'disabled title="Add COMPOSIO_API_KEY above first"' : ''} onclick="window._composioConnect('${escA(tk.slug)}')">Connect ${esc(tk.slug.toUpperCase())} →</button>`
            : `${(tk.slug === 'instagram' || tk.slug === 'youtube') ? `<button class="btn btn-primary btn-sm" onclick="window._composioSync('${escA(tk.slug)}')">↻ Sync Insights</button>` : ''}
               <button class="btn btn-ghost btn-sm" onclick="window._composioConnect('${escA(tk.slug)}')">Switch / Reconnect</button>
               <button class="btn btn-ghost btn-sm" style="color:var(--red)" onclick="window._composioDisconnect('${escA(tk.slug)}','${escA(tk.connected_account_id)}')">Disconnect</button>`
          }
        </div>
      </div>`;
    }).join('');
    const waitHtml = window._composioWaitingBanner ? `<div id="composioWaitBar" class="priv-note" style="background:#eef4ff;border-color:#93c5fd;color:#1e3a8a;margin-bottom:14px;display:flex;justify-content:space-between;align-items:center;gap:10px"><span>⏳ <b>Waiting for ${esc(window._composioWaitingBanner.toUpperCase())} login</b> in the new tab — this tab will automatically update &amp; resume when you finish or cancel.</span><button class="btn btn-ghost btn-sm" onclick="window._cancelComposioWait()">Cancel</button></div>` : '';
    window._lastComposioStatus = st;
    if (cards) {
      html += waitHtml + `<div class="sec-h" style="margin-top:6px">Connected Social Channels</div><div class="grid2" style="margin-bottom:18px">${cards}</div>`;
    } else if (waitHtml) {
      html += waitHtml;
    }

    if (igPosts.length && typeof renderIgPost === 'function') {
      html += `<div class="sec-h">Post-by-Post Instagram Insights (${igPosts.length})</div><div class="grid2">${igPosts.map(renderIgPost).join('')}</div>`;
    }
    box.innerHTML = html;
  };

  window._saveComposioKey = async function () {
    const val = ($('composioKeyInp')?.value || '').trim();
    if (!val) { toast('Please paste your Composio API key'); return; }
    try {
      await _authFetch('/api/composio/setup', { method: 'POST', body: JSON.stringify({ api_key: val }) });
      toast('Composio enabled ✓ Now connect Instagram or YouTube below!');
      loadInstagram(true);
    } catch (e) { toast('Composio key error: ' + e.message); }
  };

  let _oauthWatchCleanup = null;
  window._cancelComposioWait = function () {
    window._composioWaitingBanner = '';
    if (typeof _oauthWatchCleanup === 'function') _oauthWatchCleanup();
    _oauthWatchCleanup = null;
    loadInstagram(true);
  };

  window._composioConnect = async function (tk) {
    toast(`Opening ${tk.toUpperCase()} login in a new tab…`);
    if (typeof _oauthWatchCleanup === 'function') _oauthWatchCleanup();
    const prevMap = {};
    ((window._lastComposioStatus && window._lastComposioStatus.toolkits) || []).forEach(t => { prevMap[t.slug] = t; });
    const prevTk = prevMap[tk] || {};
    const prevCount = Array.isArray(prevTk.accounts) ? prevTk.accounts.length : (prevTk.connected ? 1 : 0);
    const prevWasConn = !!prevTk.connected;

    try {
      const r = await _authFetch('/api/composio/connect', { method: 'POST', body: JSON.stringify({ toolkit: tk }) });
      if (r.redirect_url) {
        const pop = window.open(r.redirect_url, '_blank');
        if (!pop) {
          toast('Popup blocked — opening login here and returning automatically…');
          window.location.href = r.redirect_url;
          return;
        }
        window._composioWaitingBanner = tk;
        loadInstagram(false);
        toast(`Complete ${tk.toUpperCase()} login in the new tab — you will return here automatically!`);

        let settled = false;
        let bc = null;
        let pollTimer = null;
        let maxTimer = null;
        const cleanup = () => {
          window._composioWaitingBanner = '';
          window.removeEventListener('focus', onCheck);
          document.removeEventListener('visibilitychange', onVis);
          window.removeEventListener('storage', onStorage);
          if (bc) { try { bc.close(); } catch (_) {} bc = null; }
          if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
          if (maxTimer) { clearTimeout(maxTimer); maxTimer = null; }
          _oauthWatchCleanup = null;
        };
        const finishOAuth = async (okFlag, errMsg, labelText) => {
          if (settled) return;
          settled = true;
          cleanup();
          try { if (pop && !pop.closed) pop.close(); } catch (_) {}
          try { window.focus(); } catch (_) {}
          if (okFlag) {
            toast(`${tk.toUpperCase()} connected${labelText ? ' as ' + labelText : ''} ✅`);
            await loadInstagram(true);
            if ((tk === 'instagram' || tk === 'youtube') && window._composioSync) {
              window._composioSync(tk);
            }
          } else {
            toast(`${tk.toUpperCase()} connection failed: ${errMsg || 'cancelled'}`);
            await loadInstagram(true);
          }
        };

        const checkLiveStatus = async () => {
          if (settled) return;
          try {
            const stNow = await _authFetch('/api/composio/status?refresh=1');
            const cur = (stNow.toolkits || []).find(x => x.slug === tk);
            if (!cur) return;
            const curCount = Array.isArray(cur.accounts) ? cur.accounts.length : (cur.connected ? 1 : 0);
            if ((!prevWasConn && cur.connected) || (prevWasConn && curCount > prevCount) || (cur.selected_account && cur.selected_account !== prevTk.selected_account)) {
              const lbl = cur.account_label || (cur.username ? '@' + cur.username : cur.channel_title || cur.selected_account || '');
              finishOAuth(true, '', lbl);
            }
          } catch (_) {}
        };

        const onCheck = () => { setTimeout(checkLiveStatus, 450); };
        const onVis = () => { if (!document.hidden) setTimeout(checkLiveStatus, 450); };
        const onStorage = (ev) => {
          if (ev.key !== 'brandpilot_oauth_evt' || !ev.newValue) return;
          try {
            const d = JSON.parse(ev.newValue);
            if (d && d.type === 'composio_oauth') {
              if (d.ok) setTimeout(() => finishOAuth(true, '', ''), 250);
              else finishOAuth(false, d.error || 'OAuth cancelled');
            }
          } catch (_) {}
        };
        try {
          bc = new BroadcastChannel('brandpilot_oauth');
          bc.onmessage = (msg) => {
            const d = msg && msg.data;
            if (d && d.type === 'composio_oauth') {
              if (d.ok) setTimeout(() => finishOAuth(true, '', ''), 250);
              else finishOAuth(false, d.error || 'OAuth cancelled');
            }
          };
        } catch (_) {}
        window.addEventListener('focus', onCheck);
        document.addEventListener('visibilitychange', onVis);
        window.addEventListener('storage', onStorage);
        pollTimer = setInterval(checkLiveStatus, 2500);
        maxTimer = setTimeout(() => {
          if (!settled) {
            settled = true;
            cleanup();
            loadInstagram(true);
          }
        }, 120000);
        _oauthWatchCleanup = cleanup;
      } else if (r.already_connected) {
        toast(`${tk.toUpperCase()} already connected ✅`);
        loadInstagram(true);
      } else {
        throw new Error('No OAuth redirect URL returned');
      }
    } catch (e) { toast(e.message); }
  };

  window._composioSelectAccount = async function (tk, acct) {
    try {
      await _authFetch('/api/composio/account', { method: 'POST', body: JSON.stringify({ toolkit: tk, account: acct }) });
      toast(`Switched ${tk.toUpperCase()} active account to ${acct}`);
      loadInstagram(true);
    } catch (e) { toast(e.message); }
  };

  window._composioSync = async function (tk) {
    toast(`Syncing ${tk.toUpperCase()} profile, media & A–Z insights…`);
    try {
      const r = await _authFetch('/api/composio/sync', { method: 'POST', body: JSON.stringify({ toolkit: tk }) });
      toast(`${tk.toUpperCase()} insights synced ✓ (${r.post_count ?? r.video_count ?? 0} items)`);
      loadInstagram();
    } catch (e) { toast('Sync error: ' + e.message); }
  };

  window._composioDisconnect = async function (tk, caId) {
    if (!confirm(`Disconnect ${tk.toUpperCase()} from your BrandPilot account?`)) return;
    await _authFetch('/api/composio/disconnect', { method: 'POST', body: JSON.stringify({ toolkit: tk, connected_account_id: caId }) });
    toast(`${tk.toUpperCase()} disconnected`);
    loadInstagram();
  };

  // Register Command Palette shortcuts cleanly
  if (Array.isArray(window.CMDS)) {
    window.CMDS.push(
      ['📅 30-Day Content Calendar', 'calendar', () => go('calendar')],
      ['🎵 Live Trending Audio', 'audio', () => go('audio')],
      ['🔥 Trending Reels & Shorts', 'reels', () => go('reels')],
      ['⚙️ Configure Account Profiles', 'calendar', () => { go('calendar'); window.openIntelProfileModal(); }]
    );
  }
})();

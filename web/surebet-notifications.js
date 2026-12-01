/* Notifications for current, verified surebets. No permission is requested on load. */
(function (root, factory) {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (root) root.SurebetNotifications = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const STORAGE_KEY = 'prediccions.surebet-alerts.v1';
  const DEFAULTS = Object.freeze({ enabled: false, soundEnabled: false, volume: 0, onlyWhenInactive: true });

  function normalizeSettings(value) {
    const saved = value && typeof value === 'object' ? value : {};
    const volume = Number(saved.volume);
    return {
      enabled: saved.enabled === true,
      soundEnabled: saved.soundEnabled === true,
      volume: Number.isFinite(volume) ? Math.max(0, Math.min(100, Math.round(volume))) : DEFAULTS.volume,
      onlyWhenInactive: saved.onlyWhenInactive !== false,
    };
  }

  function loadSettings(storage) {
    try { return normalizeSettings(JSON.parse(storage.getItem(STORAGE_KEY) || 'null')); }
    catch { return { ...DEFAULTS }; }
  }

  function saveSettings(storage, settings) {
    const normalized = normalizeSettings(settings);
    try { storage.setItem(STORAGE_KEY, JSON.stringify(normalized)); } catch { /* Storage can be blocked. */ }
    return normalized;
  }

  function requestPermission(environment) {
    const NotificationApi = environment && environment.Notification;
    if (!NotificationApi || typeof NotificationApi.requestPermission !== 'function') {
      return Promise.resolve('unsupported');
    }
    if (NotificationApi.permission === 'granted' || NotificationApi.permission === 'denied') {
      return Promise.resolve(NotificationApi.permission);
    }
    try { return Promise.resolve(NotificationApi.requestPermission()); }
    catch { return Promise.resolve('denied'); }
  }

  function identity(arb) {
    const legs = Array.isArray(arb && arb.legs) ? arb.legs : [];
    return JSON.stringify([
      String(arb && arb.matchup || '').trim().toLocaleLowerCase(),
      arb && (arb.date || arb.start_time_utc) || '',
      arb && (arb.competition_id || arb.competition) || '',
      arb && (arb.market_key || arb.market_name) || '',
      legs.map(leg => [leg.bookmaker || '', leg.selection_code || leg.selection || '', leg.selection_line ?? null,
        leg.settlement_key || '']).map(parts => JSON.stringify(parts)).sort(),
    ]);
  }

  function matchesFilters(arb, filters) {
    const f = filters || {};
    const legs = Array.isArray(arb && arb.legs) ? arb.legs : [];
    if (f.bookmaker && f.bookmaker !== 'all' &&
        !legs.some(leg => String(leg.bookmaker || '').toLowerCase() === f.bookmaker)) return false;
    if (f.sport && f.sport !== 'all' && f.sport !== (arb.sport || '')) return false;
    if (f.phase && f.phase !== 'all' && f.phase !== String(arb.phase || '').toLowerCase()) return false;
    const minRoi = Number(f.minRoi);
    if (Number.isFinite(minRoi) && Number(arb.profit_pct || 0) < minRoi) return false;
    const query = String(f.search || '').trim().toLocaleLowerCase();
    if (query && ![arb.matchup, arb.market_name, ...legs.map(leg => leg.selection)]
      .some(value => String(value || '').toLocaleLowerCase().includes(query))) return false;
    return true;
  }

  function makeBody(arb) {
    const books = [...new Set((arb.legs || []).map(leg => leg.bookmaker_title || leg.bookmaker).filter(Boolean))];
    return `${Number(arb.profit_pct || 0).toFixed(2)}% · ${arb.matchup || 'Partit'} · ${arb.market_name || 'Mercat'} · ${books.join(', ')}`;
  }

  function createController(options) {
    const opts = options || {};
    const seen = new Set();
    let seeded = false;

    return {
      seed(opportunities) {
        for (const arb of opportunities || []) seen.add(identity(arb));
        seeded = true;
      },
      process(allCurrent, displayed, settings, inactive) {
        const all = allCurrent || [];
        const visibleKeys = new Set((displayed || []).map(identity));
        if (!seeded) { this.seed(all); return 0; }
        const config = normalizeSettings(settings);
        let sent = 0;
        for (const arb of all) {
          const key = identity(arb);
          if (seen.has(key)) continue;
          seen.add(key);
          if (!visibleKeys.has(key) || !config.enabled) continue;
          if (config.onlyWhenInactive && !inactive) continue;
          const NotificationApi = opts.Notification;
          if (!NotificationApi || NotificationApi.permission !== 'granted') continue;
          try {
            const notification = new NotificationApi('Surebet trobada!', {
              body: makeBody(arb), silent: true, tag: key, renotify: false, data: { surebetKey: key },
            });
            notification.onclick = () => opts.onOpen && opts.onOpen(arb, key);
            if (config.soundEnabled && config.volume > 0 && opts.playSound) opts.playSound(config.volume / 100);
            sent++;
          } catch { /* Native notification APIs may fail when the page is backgrounded. */ }
        }
        return sent;
      },
      hasSeen(arb) { return seen.has(identity(arb)); },
    };
  }

  return { STORAGE_KEY, DEFAULTS, normalizeSettings, loadSettings, saveSettings, requestPermission,
    identity, matchesFilters, makeBody, createController };
});

const test = require('node:test');
const assert = require('node:assert/strict');
const alerts = require('../web/surebet-notifications.js');

const arb = (overrides = {}) => ({
  id: `changing-id-${Math.random()}`,
  matchup: 'FC Barcelona vs Real Madrid',
  date: '2026-12-10T20:00:00Z',
  competition: 'LaLiga',
  market_key: '1X2:ft',
  market_name: 'Resultat del partit',
  sport: 'soccer',
  phase: 'prematch',
  profit_pct: 12.4,
  verification_status: 'confirmed',
  legs: [
    { bookmaker: 'winamax', bookmaker_title: 'Winamax', selection: '1' },
    { bookmaker: 'bet365', bookmaker_title: 'Bet365', selection: 'X' },
  ],
  ...overrides,
});

test('default settings are silent, with zero volume and inactive-tab filtering', () => {
  assert.deepEqual(alerts.normalizeSettings(null), {
    enabled: false, soundEnabled: false, volume: 0, onlyWhenInactive: true,
  });
});

test('settings persist and volume is clamped to 0–100', () => {
  const data = new Map();
  const storage = { getItem: key => data.get(key), setItem: (key, value) => data.set(key, value) };
  alerts.saveSettings(storage, { enabled: true, soundEnabled: true, volume: 143, onlyWhenInactive: false });
  assert.equal(alerts.loadSettings(storage).volume, 100);
  assert.equal(alerts.loadSettings(storage).enabled, true);
  assert.equal(alerts.loadSettings(storage).onlyWhenInactive, false);
  alerts.saveSettings(storage, { volume: -4 });
  assert.equal(alerts.loadSettings(storage).volume, 0);
});

test('permission is requested only by an explicit call and handles unsupported, granted, and denied states', async () => {
  let requests = 0;
  assert.equal(await alerts.requestPermission({}), 'unsupported');
  const granted = { permission: 'default', requestPermission: async () => { requests++; return 'granted'; } };
  assert.equal(await alerts.requestPermission({ Notification: granted }), 'granted');
  assert.equal(requests, 1);
  assert.equal(await alerts.requestPermission({ Notification: { permission: 'denied', requestPermission: () => { requests++; } } }), 'denied');
  assert.equal(requests, 1);
});

test('all active surebet filters are applied to notification eligibility', () => {
  const match = arb();
  const filters = { bookmaker: 'winamax', sport: 'soccer', phase: 'prematch', minRoi: 10, search: 'barcelona' };
  assert.equal(alerts.matchesFilters(match, filters), true);
  assert.equal(alerts.matchesFilters(match, { ...filters, bookmaker: 'paf' }), false);
  assert.equal(alerts.matchesFilters(match, { ...filters, sport: 'tennis' }), false);
  assert.equal(alerts.matchesFilters(match, { ...filters, phase: 'live' }), false);
  assert.equal(alerts.matchesFilters(match, { ...filters, minRoi: 13 }), false);
  assert.equal(alerts.matchesFilters(match, { ...filters, search: 'arsenal' }), false);
});

test('initial opportunities are seeded and repeated updates with changed IDs do not duplicate', () => {
  const notifications = [];
  class NotificationMock {
    static permission = 'granted';
    constructor(title, options) { notifications.push({ title, options, instance: this }); }
  }
  const controller = alerts.createController({ Notification: NotificationMock });
  const original = arb();
  controller.process([original], [original], { enabled: true }, true);
  assert.equal(notifications.length, 0, 'page load must not notify existing opportunities');
  const next = arb({ profit_pct: 12.5 });
  assert.equal(controller.process([next], [next], { enabled: true }, true), 0);
  assert.equal(notifications.length, 0, 'changed transport IDs and odds must keep a stable identity');
  const newer = arb({ matchup: 'Girona vs Sevilla' });
  assert.equal(controller.process([original, newer], [newer], { enabled: true }, true), 1);
  assert.equal(controller.process([original, newer], [newer], { enabled: true }, true), 0);
  assert.equal(notifications[0].title, 'Surebet trobada!');
  assert.equal(notifications[0].options.silent, true);
  assert.match(notifications[0].options.body, /12\.40%.*Girona vs Sevilla.*Resultat del partit.*Winamax, Bet365/);
});

test('phase changes do not make an existing match and market look like a new opportunity', () => {
  assert.equal(alerts.identity(arb()), alerts.identity(arb({ phase: 'live' })));
});

test('only-inactive preference suppresses active tab notifications and allows hidden-tab alerts', () => {
  const made = [];
  class NotificationMock {
    static permission = 'granted';
    constructor(title, options) { made.push({ title, options }); }
  }
  const active = arb();
  const background = arb({ matchup: 'Girona vs Sevilla' });
  const controller = alerts.createController({ Notification: NotificationMock });
  controller.seed([active]);
  assert.equal(controller.process([active, background], [background], { enabled: true, onlyWhenInactive: true }, false), 0);
  assert.equal(made.length, 0);
  const next = arb({ matchup: 'Athletic vs Osasuna' });
  assert.equal(controller.process([active, background, next], [next], { enabled: true, onlyWhenInactive: true }, true), 1);
});

test('filters and settings prevent notification floods when changed after page load', () => {
  const made = [];
  class NotificationMock {
    static permission = 'granted';
    constructor(title, options) { made.push({ title, options }); }
  }
  const base = arb();
  const controller = alerts.createController({ Notification: NotificationMock });
  controller.seed([base]);
  const newOpportunity = arb({ matchup: 'Girona vs Sevilla' });
  assert.equal(controller.process([base, newOpportunity], [], { enabled: true }, true), 0, 'filtered-out item is not notified');
  assert.equal(controller.process([base, newOpportunity], [newOpportunity], { enabled: true }, true), 0, 'changing filters does not replay a notification');
  const disabled = arb({ matchup: 'Athletic vs Osasuna' });
  assert.equal(controller.process([base, newOpportunity, disabled], [disabled], { enabled: false }, true), 0);
  assert.equal(made.length, 0);
});

test('sound uses an independent configurable volume and never starts at the silent defaults', () => {
  const made = [];
  const playedVolumes = [];
  class NotificationMock {
    static permission = 'granted';
    constructor(title, options) { made.push({ title, options }); }
  }
  const controller = alerts.createController({
    Notification: NotificationMock,
    playSound: volume => playedVolumes.push(volume),
  });
  const first = arb();
  controller.seed([first]);
  const quiet = arb({ matchup: 'Girona vs Sevilla' });
  controller.process([first, quiet], [quiet], { enabled: true, soundEnabled: false, volume: 80 }, true);
  assert.deepEqual(playedVolumes, []);
  const audible = arb({ matchup: 'Athletic vs Osasuna' });
  controller.process([first, quiet, audible], [audible], { enabled: true, soundEnabled: true, volume: 35 }, true);
  assert.deepEqual(playedVolumes, [0.35]);
  const zero = arb({ matchup: 'Espanyol vs Getafe' });
  controller.process([first, quiet, audible, zero], [zero], { enabled: true, soundEnabled: true, volume: 0 }, true);
  assert.deepEqual(playedVolumes, [0.35]);
  assert.ok(made.every(item => item.options.silent === true));
});

test('notification click returns the matching opportunity to the app', () => {
  let opened = null;
  let latestNotification = null;
  class NotificationMock {
    static permission = 'granted';
    constructor(title, options) { this.options = options; latestNotification = this; }
  }
  const controller = alerts.createController({ Notification: NotificationMock, onOpen: item => { opened = item; } });
  const first = arb();
  controller.seed([first]);
  const next = arb({ matchup: 'Girona vs Sevilla' });
  controller.process([first, next], [next], { enabled: true }, true);
  latestNotification.onclick();
  assert.equal(opened, next);
});

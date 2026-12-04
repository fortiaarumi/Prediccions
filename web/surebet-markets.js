/* Contracte de mercats del monitor. Els camps estructurats i la clau han de concordar. */
const SurebetMarkets = (() => {
  const stats = {
    points:'Punts', rebounds:'Rebots', assists:'Assistències', threes:'Triples',
    pra:'Punts + Rebots + Assistències', pr:'Punts + Rebots', pa:'Punts + Assistències',
    ra:'Rebots + Assistències', steals:'Robatoris', blocks:'Taps', stocks:'Robatoris + Taps',
    fouls_won:'Faltes rebudes', fouls_committed:'Faltes comeses', fouls:'Faltes',
    shots:'Xuts', shots_on_target:'Xuts a porteria', goals:'Gols', corners:'Córners',
    games:'Jocs', sets:'Sets', cards:'Targetes', offsides:'Fores de joc',
    incl_ot:'Inclou pròrroga', dnb:'Empat anul·lat', regulation:'Temps reglamentari',
    asian_goals:'Gols · asiàtic', asian_corners:'Córners · asiàtic', european_goals:'Gols · europeu'
  };
  const names = {'1X2':'Resultat del partit', HANDICAP:'Hàndicap', OVER_UNDER:'Més/Menys',
    PLAYER_PROP:'Estadística del jugador', DOUBLE_CHANCE:'Doble oportunitat', ODD_EVEN:'Parell/Senar',
    MONEYLINE:'Guanyador', BTTS:'Ambdós equips marquen'};
  const crosses = {
    DOUBLE_CHANCE_1X_VS_2:['HOME_OR_DRAW','AWAY'],
    DOUBLE_CHANCE_X2_VS_1:['DRAW_OR_AWAY','HOME'],
    DOUBLE_CHANCE_12_VS_X:['HOME_OR_AWAY','DRAW']
  };
  const outcomes = {'1':'HOME','2':'AWAY',X:'DRAW','1X':'HOME_OR_DRAW',X2:'DRAW_OR_AWAY','12':'HOME_OR_AWAY'};
  const pretty = value => String(value || '').replaceAll('_',' ');
  const number = value => value.toLocaleString('ca-ES', {maximumFractionDigits:6});
  const numeric = value => /^[+-]?\d+(?:[.,]\d+)?$/.test(String(value ?? '').trim())
    && Number.isFinite(Number(String(value).replace(',','.'))) ? Number(String(value).replace(',','.')) : null;
  function periodLabel(period) {
    if (period === 'ft') return '';
    if (period === '1h') return '1a part';
    if (period === '2h') return '2a part';
    const match = /^(set|q|quarter|p|period|inning)_?(\d+)$/.exec(period);
    if (!match) return pretty(period);
    const noun = {q:'quart',quarter:'quart',set:'set',p:'període',period:'període',inning:'inning'}[match[1]];
    const suffix = ['','r','n','r','t'][Number(match[2])] ?? 'è';
    return match[2] + suffix + ' ' + noun;
  }
  function parse(row) {
    const key = String(row.market_key || '');
    const pipe = key.indexOf('|');
    const parts = (pipe < 0 ? key : key.slice(0,pipe)).split(':');
    const tail = pipe < 0 ? '' : key.slice(pipe+1);
    const type = parts.shift();
    const cross = Object.hasOwn(crosses,type);
    const keyLine = parts.length && numeric(parts.at(-1)) !== null ? numeric(parts.pop()) : null;
    const keyPeriod = cross ? tail : parts.pop() || '';
    const period = row.market_period || keyPeriod;
    const line = row.market_line == null ? keyLine : numeric(row.market_line);
    const player = type === 'PLAYER_PROP' ? tail : '';
    const variant = parts.join(':');
    const [home,away] = String(row.matchup || '').split(/\s+vs\.?\s+/i);
    const match = /^(.*?)(?:_(home|away))?(?:_(regulation|paf|winamax))?$/.exec(variant);
    const unit = Object.hasOwn(stats,match[1]) ? stats[match[1]] : pretty(match[1]);
    const team = match[2] && (match[2] === 'home' ? home || 'equip local' : away || 'equip visitant');
    const rule = match[3] && (stats[match[3]] || match[3]);
    const periodText = periodLabel(period);
    const title = [cross ? 'Doble oportunitat vs 1X2' : names[type] || pretty(type),unit,team,player,
      periodText,line == null ? '' : number(line),rule].filter(Boolean).join(' · ');
    const legs = Array.isArray(row.bookmakers) ? row.bookmakers : [];
    const conflict = (row.market_period && keyPeriod && row.market_period !== keyPeriod)
      || (row.market_line != null && (line === null || (keyLine !== null && line !== keyLine)))
      || (type === 'HANDICAP' && line !== null && legs.some(l => {
        const code = outcomes[l?.selection] || l?.selection;
        const expected = code === 'AWAY' ? -line : line;
        const signedLabel = /\s([+−-]\d+(?:[.,]\d+)?)\s*$/.exec(l?.outcome_label || '');
        return (l?.selection_line != null && numeric(l.selection_line) !== expected)
          || (signedLabel && numeric(signedLabel[1].replace('−','-')) !== expected);
      }));
    const selections = legs.map(l => outcomes[l?.selection] || l?.selection);
    const incompleteCross = cross && (legs.length !== 2 || !crosses[type].every(code => selections.includes(code)));
    return {type,title,line,periodText,unit,team,player,home,away,variant,cross,
      invalid: Boolean(conflict || incompleteCross), returnPossible: variant === 'dnb'
        || (['HANDICAP','OVER_UNDER','PLAYER_PROP'].includes(type) && Number.isInteger(line))};
  }
  function selection(leg,m) {
    const code = outcomes[leg.selection] || leg.selection;
    const side = code === 'HOME' ? m.home : code === 'AWAY' ? m.away : '';
    let label;
    if (m.type === 'HANDICAP' && side) {
      const line = m.line === null ? numeric(leg.selection_line) : code === 'AWAY' ? -m.line : m.line;
      label = line === null ? leg.outcome_label || side + ' · línia sense confirmar'
        : side + ' ' + (line > 0 ? '+' : '') + number(line).replace('-','−');
    } else if (['OVER','UNDER'].includes(code)) {
      label = [code === 'OVER' ? 'Més de' : 'Menys de',m.line === null ? 'línia pendent' : number(m.line),
        m.unit.toLowerCase(),m.team && 'de '+m.team,m.player && '· '+m.player].filter(Boolean).join(' ');
    } else {
      label = {HOME_OR_DRAW:'1X', DRAW_OR_AWAY:'X2', HOME_OR_AWAY:'12', DRAW:m.cross?'X':'Empat',
        ODD:'Senar', EVEN:'Parell', YES:'Sí', NO:'No'}[code];
      if (side) label = m.cross ? (code === 'HOME' ? '1' : '2') + ' · ' + side : 'Victòria de '+side;
    }
    return [label || leg.outcome_label || leg.selection || 'Selecció pendent',m.periodText].filter(Boolean).join(' · ');
  }
  return {parse,selection};
})();
if (typeof module !== 'undefined') module.exports = SurebetMarkets;

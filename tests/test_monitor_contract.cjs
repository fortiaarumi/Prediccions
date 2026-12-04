const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {parse,selection} = require('../web/surebet-markets.js');
const makeCycle = require('./fixtures/surebet-cycle.js');

const cases = [
  ['HANDICAP:points:ft:-7.5','Hàndicap · Punts · -7,5'],
  ['HANDICAP:ft:0.0','Hàndicap · 0'],
  ['OVER_UNDER:goals:ft:2.5','Gols'], ['OVER_UNDER:shots_on_target_away:1h:3.5','Xuts a porteria · Beta · 1a part · 3,5'],
  ['PLAYER_PROP:stocks:ft:2.5|María del Mar | Júnior','Robatoris + Taps · María del Mar | Júnior'],
  ['ODD_EVEN:points:ft','Parell/Senar · Punts'],['ODD_EVEN:goals:ft','Parell/Senar · Gols'],
  ['MONEYLINE:incl_ot:ft','Guanyador · Inclou pròrroga'],['MONEYLINE:dnb:1h','Guanyador · Empat anul·lat · 1a part'],
  ['DOUBLE_CHANCE:ft','Doble oportunitat'],['MONEYLINE:set_2','2n set'],
  ['OVER_UNDER:new_unit:q3:0','new unit · 3r quart · 0'],['MONEYLINE:sudden_death','sudden death']
];
for (const [key,label] of cases) test(key,()=>{
  assert.ok(parse({market_key:key,matchup:'Alpha vs Beta'}).title.includes(label));
});
for (const [key,codes] of [['1X_VS_2',['HOME_OR_DRAW','AWAY']],['X2_VS_1',['DRAW_OR_AWAY','HOME']],['12_VS_X',['HOME_OR_AWAY','DRAW']]]) {
  test(key,()=>{
    const row={market_key:'DOUBLE_CHANCE_'+key+'|1h',bookmakers:codes.map(selection=>({selection}))};
    assert.equal(parse(row).invalid,false);
    assert.ok(parse(row).title.includes('1a part'));
    assert.equal(parse({...row,bookmakers:[row.bookmakers[0],row.bookmakers[0]]}).invalid,true);
  });
}
test('perspectiva local, conflicte de línia i període',()=>{
  const row={market_key:'HANDICAP:points:ft:-7.5',market_period:'ft',market_line:'-7.50',matchup:'Alpha vs Beta'};
  const m=parse(row);
  assert.equal(selection({selection:'AWAY'},m),'Beta +7,5');
  assert.equal(selection({selection:'HOME'},m),'Alpha −7,5');
  assert.equal(parse({...row,market_line:'+7.5'}).invalid,true);
  assert.equal(parse({...row,market_period:'1h'}).invalid,true);
  assert.equal(parse({...row,bookmakers:[{selection:'AWAY',outcome_label:'2 (Beta) -7.5'}]}).invalid,true);
  assert.ok(parse({market_key:'OVER_UNDER:ft:0'}).returnPossible);
});

test('RPC, vista, expiració i aïllament de dos agents',async()=>{
  const {PGlite}=require('@electric-sql/pglite');
  const db=new PGlite();
  try {
    await db.exec("create role anon; create role authenticated; create schema auth; create table auth.users(id uuid primary key); create function auth.uid() returns uuid language sql stable as $$select current_setting('request.jwt.claim.sub',true)::uuid$$; grant usage on schema auth to authenticated;");
    assert.equal(fs.readFileSync('migrations/010_safe_partial_monitor_cycles_and_shared_quota.sql','utf8'),fs.readFileSync('supabase/migrations/20261204120000_safe_partial_monitor_cycles_and_shared_quota.sql','utf8'));
    for (const f of fs.readdirSync('migrations').filter(x=>/^0(?:0[1-9]|10)_/.test(x)).sort()) await db.exec(fs.readFileSync('migrations/'+f,'utf8'));
    const quota=(await db.query('select hard_monthly_limit,preventive_global_stop from moviodds_global_quota')).rows[0];
    assert.equal(quota.hard_monthly_limit,500);assert.equal(quota.preventive_global_stop,480);
    const users=['10000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000002'];
    for (const id of users) {
      await db.query('insert into auth.users values ($1)',[id]);
      await db.query("insert into app_users(user_id,email,role) values($1,$2,'agent')",[id,id+'@test.invalid']);
      await db.query('insert into daemon_agents(agent_user_id,owner_user_id,agent_name) values($1,$1,$2)',[id,id]);
    }
    const login = id => db.query("select set_config('request.jwt.claim.sub',$1,false)",[id]);
    const publish = (rows,status={}) => db.query("select publish_monitor_cycle($1::jsonb,'{}','{}',$2::jsonb) as r",[JSON.stringify(status),JSON.stringify(rows)]);
    const allActive={bet365:{status:'active'},betway:{status:'active'},betfair_sportsbook:{status:'active'},paf:{status:'active'}};
    const read = async()=> (await db.query('select * from v_active_surebets')).rows;
    const rows=makeCycle();
    await login(users[0]);
    assert.equal((await publish(rows)).rows[0].r.upserted,17);
    const all=await read();
    assert.equal(all.filter(x=>x.opportunity_type==='SUREBET').length,4);
    assert.equal(all.filter(x=>x.opportunity_type==='NEAR_ARB').length,13);
    assert.deepEqual(all.find(x=>x.opportunity_key===rows[0].opportunity_key).bookmakers,rows[0].bookmakers);
    await publish(rows.slice(1),{betway:{status:'error'},bet365:{status:'active'},paf:{status:'active'},betfair_sportsbook:{status:'active'}});
    assert.equal((await read()).length,17,'a failed bookmaker must not hide an omitted opportunity');
    await publish(rows.slice(1),allActive);
    assert.equal((await read()).length,16,'a complete cycle may stale an omitted opportunity when every contributing book is active');
    await publish(rows,allActive);
    await publish([rows[1],rows[1]]);
    assert.equal((await read()).length,17,'unknown bookmaker status is conservative');
    await login(users[1]);await publish(rows);assert.equal((await read()).length,34);
    await login(users[0]);await publish([]);assert.equal((await read()).length,34,'an empty cycle must not affect either agent');
    await login(users[1]);await publish(rows.slice(4),allActive);assert.equal((await read()).length,30);
    await publish(rows.slice(0,4),allActive);assert.equal((await read()).length,21);
    await db.exec("update surebet_opportunities set expires_at=now()-interval '1 second'");assert.equal((await read()).length,0);
    await db.exec('set role anon');await assert.rejects(read(),{code:'42501'});
  } finally {await db.close();}
});

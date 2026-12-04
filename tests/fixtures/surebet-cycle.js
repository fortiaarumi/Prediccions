// Fixtures locals. Cap credencial ni client de publicació.
function makeContractCycle(now = Date.now()) {
  const cases = [
    ['Tottenham vs Fulham','soccer','1X2:ft',1.52,['HOME','DRAW','AWAY'],['betway','bet365','bet365']],
    ['Vendsyssel FF vs AaB','soccer','OVER_UNDER:goals:ft:2.5',0.41,['OVER','UNDER'],['bet365','betfair_sportsbook']],
    ['Nicholls State Colonels vs UT-Rio Grande Valley Vaqueros','basketball','OVER_UNDER:points:1h:67.5',2.25,['OVER','UNDER'],['bet365','paf']],
    ['Portland Trail Blazers vs Utah Jazz','basketball','PLAYER_PROP:stocks:ft:2.5|Donovan Clingan',0.51,['OVER','UNDER'],['bet365','paf']]
  ];
  for (let i=0;i<13;i++) cases.push(['Local '+i+' vs Visitant '+i,'soccer','OVER_UNDER:goals:ft:2.5',-0.8,['OVER','UNDER'],['paf','betway']]);
  return cases.map(([matchup,sport,market_key,roi,selections,books],i) => {
    const parity = selections.length * (1 + roi / 100);
    return {opportunity_key:'contract-'+i, opportunity_type:roi > 0 ? 'SUREBET':'NEAR_ARB', sport,matchup,market_key,
      market_period:i===2?'1h':'ft',market_line:i===0?null:i===2?'67.5':'2.5',net_roi_pct:roi,
      phase:'prematch',source_pipeline:'WINDOWS_AGENT',start_time_utc:new Date(now+7200000).toISOString(),
      calculated_at:new Date(now).toISOString(),expires_at:new Date(now+470000).toISOString(),
      bookmakers:selections.map((selection,index)=>({selection,bookmaker:books[index],odd:parity,
        captured_at:new Date(now-3000).toISOString(),source_updated_at:null,
        ...(roi>0?{verification_status:'confirmed'}:{})}))};
  });
}
if (typeof module !== 'undefined') module.exports = makeContractCycle;

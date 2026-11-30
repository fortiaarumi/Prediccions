// Quotes de prova exclusives del navegador de QA i de la previsualització local.
function makeReviewRows({ids, odd = 1.63, reverse = false, expired = false}) {
  const now = Date.now();
  return ids.map(id => {
    const legs = [
      {bookmaker:'PAF',selection:'OVER',selection_line:3.5,odd:id===1?odd:1.63},
      {bookmaker:'Betfair Sportsbook',selection:'UNDER',selection_line:3.5,odd:2.60}
    ].map(l=>({...l,captured_at:new Date(now-3000).toISOString(),verification_status:'confirmed'}));
    return {opportunity_key:'qa-'+id,sport:'soccer',competition:'Qualificació · mostra local',
      matchup:id===1?'Ucraïna (F) vs Anglaterra (F)':'Partit de prova '+id,market_key:'OVER_UNDER:goals:ft:3.5',
      phase:'prematch',start_time_utc:new Date(now+86400000).toISOString(),source_pipeline:'WINDOWS_AGENT',
      verification_status:'confirmed',expires_at:new Date(now+(expired&&id===1?-1:45000)).toISOString(),
      net_roi_pct:100*(1/(1/(id===1?odd:1.63)+1/2.60)-1),bookmakers:reverse?legs.reverse():legs};
  });
}

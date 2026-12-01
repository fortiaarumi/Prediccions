# Refresc local de quotes verificades

## Components

- `adapters/winamax_surebet_sqlite.py` llegeix una sola execució Winamax de SurebetMonitor amb SQLite en mode `ro` i associa els partits per competició, equips en ordre i minut UTC exacte.
- `scripts/build_surebet_quote_snapshot.py` transforma aquesta lectura en un snapshot local normalitzat. No consulta Winamax ni escriu al fitxer de dades actiu.
- `adapters/quote_refresh.py` valida el format compartit `prediccions.validated-odds-capture/v1`, prepara les quotes, el valor de les apostes i les combinades amb els motors existents, i retorna un pla sense mutar l'entrada.
- `scripts/refresh_quotes_from_snapshot.py` ofereix `--dry-run` i `--apply` explícits per consumir snapshots de qualsevol font que pugui demostrar la seva captura i identitat.

No hi ha cap cron nou ni cap dependència de SurebetMonitor al pipeline autònom. La font futura haurà d'entregar el mateix format validat.

## Dry-run local des d'una captura existent

PowerShell:

```powershell
$snapshot = Join-Path $env:TEMP 'winamax-validated-snapshot.json'
python scripts/build_surebet_quote_snapshot.py `
  --database 'C:\path\to\SurebetMonitor\data\surebetmonitor.db' `
  --run-id 283 `
  --snapshot-out $snapshot
python scripts/refresh_quotes_from_snapshot.py `
  --snapshot $snapshot `
  --target-data 'web/data/data.json' `
  --dry-run
```

El pla indica partits actualitzables, grups rebutjats, apostes de valor recalculades, combinades regenerades, hash del fitxer de destinació i confirma `writes_performed: false`. Per aplicar, cal substituir `--dry-run` per `--apply`; el CLI rebutja snapshots antics, no publicables o sense canvis elegibles.

## Validacions i límits

- Només s'accepten mercats complets i actius amb el conjunt exacte de seleccions requerit. Cada grup ha de tenir un `capture_id`, un `raw_ref` coherent i timestamps originals idèntics per a totes les seleccions.
- La frescor màxima és dues hores, amb fins a cinc minuts de desviació futura. El snapshot també ha de ser actual en el moment d'aplicar-lo.
- La correspondència exigeix una única predicció objectiu, competició idèntica, equips en ordre i identitat de partit validada. No es fan associacions aproximades.
- Una quota Winamax existent amb un timestamp igual o posterior es conserva. Les quotes de les altres cases i els seus millors preus es mantenen.
- Només s'actualitzen mercats presents a la captura. El valor es calcula amb probabilitats ja exportades; no s'executa el model predictiu.
- Les combinades només consumeixen mercats Winamax del mateix `source_capture_id`, i només es regeneren abans que comenci la jornada/data.
- `--apply` comprova que el JSON no hagi canviat després del dry-run i usa un bloqueig exclusiu i reemplaçament atòmic. No actualitza Supabase ni fa deploy.
- Els snapshots marcats `historical_replay_only` no es poden refrescar.

El manifest per a altres fonts ha d'incloure `schema`, `bookmaker`, `source_capture_id`, `as_of`, `publishable`, `freshness_policy` i `fixtures`. Cada fixture necessita `target_match_id`, `competition_id`, `event_metadata_source: "validated_fixture_match"`, `source_capture_id` i grups amb seleccions i timestamps explícits. Un snapshot sense aquestes proves és rebutjat o només apareix com a saltat al dry-run.

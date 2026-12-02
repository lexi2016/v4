const SHA256 = /^[0-9a-f]{64}$/;
const ARTIFACTS = Object.entries({report:'日报 MD', result:'结果 JSON', script:'选股脚本'});
const TIERS = {CORE_LE35:'核心', RESERVE_GT35_LE45:'备选'};

export async function loadPerfectPattern(base, day, loadJson) {
  const {source_date, observation_date} = day;
  const revision = day.composite_publication_id ?? (day.revision_scope === 'OWNER_ONLY' ? day.revision : null);
  const query = new URLSearchParams({close_date: source_date, observation_date});
  if (revision !== null) {
    if (!SHA256.test(revision)) throw Error('PERFECT_PATTERN_REVISION_UNBOUND');
    query.set('revision', revision);
  }
  const manifest = await loadJson(base + '/perfect-pattern?' + query);
  if (!['PARTIAL', 'READY'].includes(manifest?.status) || manifest.close_date !== source_date ||
      manifest.observation_date !== observation_date || !SHA256.test(manifest.source_generation ?? '') ||
      !SHA256.test(manifest.input_sha256 ?? '') || manifest.RESEARCH_ONLY !== true ||
      manifest.NO_GO !== true || manifest.FIT !== 0 || manifest.orders !== 0) throw Error('PERFECT_PATTERN_DATE_UNBOUND');
  const artifactRevision = manifest.revision ?? null;
  if ((revision !== null && artifactRevision !== revision) || (artifactRevision !== null &&
      (!SHA256.test(artifactRevision) || !SHA256.test(manifest.publication_version ?? ''))))
    throw Error('PERFECT_PATTERN_REVISION_UNBOUND');
  const legacy = base + '/perfect-pattern/' + source_date + '/original';
  const native = base + '/days/' + source_date + '/perfect-pattern/original';
  const original = manifest.original_base ?? legacy;
  if ((original !== legacy && original !== native) || (artifactRevision !== null && original !== native))
    throw Error('PERFECT_PATTERN_ARTIFACT_ROUTE_INVALID');
  const links = ARTIFACTS.map(([key, label]) => {
    const sha = manifest.files?.[key]?.sha256;
    if (!SHA256.test(sha ?? '')) throw Error('PERFECT_PATTERN_ARTIFACT_UNBOUND');
    const parameters = new URLSearchParams({sha256: sha});
    if (artifactRevision !== null) parameters.set('revision', artifactRevision);
    return [label, original + '/' + key + '?' + parameters];
  });
  const raw = await loadJson(links[1][1]);
  const compact = source_date.replaceAll('-', '');
  if (String(raw?.used_date) !== compact || String(raw.source?.next_trading_session) !== observation_date.replaceAll('-', '') ||
      raw.date_fallback !== false || raw.source.generation_id !== manifest.source_generation ||
      raw.source.input_sha256 !== manifest.input_sha256) throw Error('PERFECT_PATTERN_ORIGINAL_IDENTITY_INVALID');
  const {matches, unknown} = raw.groups;
  const counts = manifest.counts;
  const symbols = new Set();
  const rows = [...matches, ...unknown].map((row, index) => {
    const watch = index >= matches.length;
    if (!/^[0-9]{6}\.(SH|SZ)$/.test(row.code) || symbols.has(row.code) || !(row.tier in TIERS) ||
        row.risk_status !== (watch ? 'UNKNOWN' : 'CLEAR') || !Number.isFinite(row.close) ||
        !Number.isFinite(row.close_change)) throw Error('PERFECT_PATTERN_ROW_INVALID');
    symbols.add(row.code);
    return {symbol:row.code, name:row.name || row.historical_name || row.code,
            close:row.close, change_pct:row.close_change*100, rank:index+1,
            tier:TIERS[row.tier], risk_pending:watch};
  });
  if (counts.core !== rows.filter(row => row.tier === '核心' && !row.risk_pending).length ||
      counts.reserve !== rows.filter(row => row.tier === '备选' && !row.risk_pending).length ||
      counts.risk_unknown !== unknown.length) throw Error('PERFECT_PATTERN_COUNT_INVALID');
  return {rows, counts, links, risk_date:manifest.risk_date};
}

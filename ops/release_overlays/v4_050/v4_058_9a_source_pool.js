async function fillExactClosePool(report,date,pin) {
  const projection=exactClosePoolProjection;
  const entry=report.dates.find(row=>row.date===date);
  if (!entry||date!==projection.date||typeof pin!=="string") return report;
  if(entry.top200?.publication_id!==projection.top200_publication_id||
     entry.top200?.input_sha256!==projection.top200_input_sha256||
     entry.stocks?.length!==200)throw new Error("同日榜单与来源池口径不一致");
  const url="/api/v4/preselection-pools?"+new URLSearchParams({date,limit:1,offset:0});
  const response=await fetch(_t(url,pin),{cache:"no-store"});
  if(!response.ok)throw new Error("同日来源池汇总待核（HTTP "+response.status+"）");
  const summary=await response.json();
  vt(summary,pin);
  if(summary.selected_date!==date||summary.trade_date!==date||
     summary.input_fingerprint!==projection.pool_fingerprint||
     summary.shared_d1_display?.manifest_sha256!==projection.shared_display_manifest_sha256||
     summary.a_source_only_row_count!==projection.a_pool.selected_count||
     summary.write_policy!=="read_only"||summary.buy_gate_updated!==false||summary.orders_sent!==false)
    throw new Error("同日来源池发布绑定已变，汇总待核");
  const stocks=entry.stocks.map(row=>{
    const groups=projection.top200_pool_memberships[row.code]||[];
    return {...row,pool_hit:groups.length>0,pool_memberships:groups};
  });
  const sharedHits=stocks.filter(row=>row.pool_hit&&row.stage_memberships.length);
  const hit=stocks.filter(row=>row.pool_hit).length;
  if(hit!==projection.a_pool.hit_count)throw new Error("同日来源池命中回读不一致");
  return {...report,detail_projection:{...(report.detail_projection||{}),a_source_pool:{date,publication_id:pin,
    input_fingerprint:summary.input_fingerprint,unique_rows:projection.a_pool.selected_count,route:"preselection-pools"}},
    dates:report.dates.map(row=>row===entry?{...entry,stocks,
      a_pool:{...projection.a_pool,publication_id:pin},
      pool_stage_top200_intersection:{count:sharedHits.length,symbols:sharedHits.map(r=>r.code).sort()}}:row)};
}

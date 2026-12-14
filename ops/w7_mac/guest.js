(() => {
  if (location.host!=="quote.eastmoney.com" || location.hash!=="#hs_a_board") return "GUEST_FAILED"
  const query=performance.getEntriesByType("resource").map(r=>new URL(r.name))
     .find(u=>u.host==="pushguest.eastmoney.com" && u.pathname==="/api/qt/clist/get")
  if (!query || query.searchParams.get("fid")!=="f3" || query.searchParams.get("po")!=="1") return "WAIT"
  const rows=[...document.querySelectorAll("tbody tr")].map(r=>[...r.cells].map(c=>c.innerText.trim()))
     .filter(x=>/^\d+$/.test(x[0]) && /^\d{6}$/.test(x[1]) && /^-?[\d.]+%$/.test(x[5]))
  const acc=window.w7Guest || []
  if (rows.length!==20 || rows[0][0]!==String(acc.length+1)) return "WAIT"
  for (const row of rows) {
    if (Number(row[0])!==acc.length+1) return "GUEST_FAILED"
    acc.push({f12:row[1],f14:row[2],f3:Number(row[5].replace("%",""))})
  }
  window.w7Guest=acc
  if (acc.length===200) return JSON.stringify(acc)
  const next=[...document.querySelectorAll("a[data-pi]")].find(a=>a.offsetWidth && a.innerText.trim()===String(1+acc.length/20)) || [...document.querySelectorAll('a[title="下一页"]')].find(a=>a.offsetWidth)
  if(!next) return "GUEST_FAILED"
  next.click()
  return "WAIT"
})()

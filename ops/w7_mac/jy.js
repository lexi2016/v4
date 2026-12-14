(() => {
  const text = document.body.innerText
  if (!performance.getEntriesByType("resource").some(r =>
        new URL(r.name).pathname.endsWith("/action/field"))) {
    return text.includes("登录注册") ? "JYGS_COOKIE_EXPIRED" : "JYGS_NO_FIELD"
  }
  const day = location.pathname.split("/").pop()
  if (!text.includes(day.replaceAll("-", ".")) && !document.title.includes(day)) return "JYGS_DATE_UNKNOWN"
  // Only visible, uniquely identified issuer text rendered by the site's own API.
  const rows = {}
  for (const el of document.querySelectorAll("tr, .stock-item, .action-item, .stock-row, .field-stock-item")) {
    const line = el.innerText || ""
    const codes = [...new Set(line.match(/(?<!\d)\d{6}(?!\d)/g) || [])]
    const fact = el.querySelector(".reason,.stock-reason,.analysis,.article-title,.stock-content,.action-reason")?.innerText
    if (codes.length === 1 && fact?.trim()) rows[codes[0]] = [line.slice(0,160),fact.trim().slice(0,120)]
  }
  if (Object.keys(rows).length) return JSON.stringify(rows)
  return text.includes("登录注册") ? "JYGS_COOKIE_EXPIRED" : "JYGS_NO_ROWS"
})()

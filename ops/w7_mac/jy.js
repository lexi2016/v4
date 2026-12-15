(() => {
  const text = document.body?.innerText || ""
  const day = location.pathname.match(/^\/action\/(\d{4}-\d{2}-\d{2})\/?$/)?.[1]
  if (!day || !document.title.includes(day)) return "JYGS_WAIT_DATE"
  const field = performance.getEntriesByType("resource").filter(r =>
    new URL(r.name).pathname.endsWith("/action/field"))
  const auth = field.some(r => r.responseStatus === 401)
  if (auth) return "JYGS_AUTH_401"
  const visible = el => !!el && !!el.getClientRects().length &&
    getComputedStyle(el).visibility !== "hidden"
  const tabs = [...document.querySelectorAll(".yd-tabs_item")]
  const ai = tabs.find(el => el.innerText.includes("AI实时异动"))
  const manual = tabs.find(el => el.innerText.includes("人工异动解析"))
  if (!ai || !manual) return "JYGS_WAIT_TABS"
  const state = window.__w7PostTabs ||= {stage: "start", polls: 0}
  const link = el => {
    const a = el.querySelector('a[href*="/a/"]')
    if (!a) return ""
    const u = new URL(a.href, location.href)
    return u.origin === location.origin && /^\/a\/[a-z0-9]+\/?$/i.test(u.pathname)
      ? u.origin + u.pathname : ""
  }
  const pick = (el, sel) => {
    const node = el.querySelector(sel)
    return visible(node) ? node.innerText.trim() : ""
  }
  const time = s => s.match(/(?:^|\s)(\d{1,2}:\d{2}(?::\d{2})?)(?=\s|$)/)?.[1] || ""
  if (state.stage === "start") {
    if (++state.polls < 10) return "JYGS_WAIT_HYDRATION"
    ai.click()
    state.stage = "ai"
    state.polls = 0
    return "JYGS_WAIT_AI"
  }
  if (state.stage === "ai") {
    state.polls++
    const m = text.match(/涨停\s*(\d+)\s*·\s*大涨\s*(\d+)\s*实时更新中/)
    const articles = [...document.querySelectorAll("article.ai-stock")].filter(visible)
    const ready = m && Number(m[1]) + Number(m[2]) > 0 &&
      articles.length === Number(m[1]) + Number(m[2])
    if (state.polls < 6 || (!ready && state.polls < 10)) return "JYGS_WAIT_AI"
    const rows = articles.map(el => ({
      code: pick(el, ".ai-stock-code").match(/(\d{6})$/)?.[1] || "",
      name: pick(el, ".ai-stock-name"), sector: pick(el, ".ai-stock-sector"),
      summary: pick(el, ".ai-stock-summary"), time: pick(el, ".ai-stock-time"),
      url: link(el) || location.origin + "/action/" + day
    }))
    state.ai = {counts: m ? [Number(m[1]), Number(m[2])] : null, rows,
      observed_at: new Date().toISOString()}
    manual.click()
    state.stage = "manual"
    state.polls = 0
    return "JYGS_WAIT_MANUAL"
  }
  state.polls++
  const m = text.match(/人工异动解析\s*·\s*(\d+)/)
  const elements = [...document.querySelectorAll("ul.td-box > li.row")].filter(visible)
  const ready = m && elements.length === Number(m[1])
  if (state.polls < 6 || (!ready && state.polls < 10)) return "JYGS_WAIT_MANUAL"
  const rows = elements.map(el => {
    const cells = [...el.querySelectorAll(".td")].filter(visible)
    const line = cells[0]?.innerText.trim() || ""
    const body = [...el.querySelectorAll(".expound,.color-444")].find(visible)
    return {
      code: el.innerText.match(/(?:sh|sz|bj)(\d{6})/i)?.[1] || "",
      name: line.split("\n")[0].trim(), sector: "",
      summary: body?.innerText.trim() || "", time: time(el.innerText), url: link(el)
    }
  })
  return JSON.stringify({day, ai: state.ai, manual: {count: m ? Number(m[1]) : null, rows,
    observed_at: new Date().toISOString()},
    field_seen: field.length > 0})
})()

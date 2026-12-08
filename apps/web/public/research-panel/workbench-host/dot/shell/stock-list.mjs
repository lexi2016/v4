function updateCell(visible, desired) {
  if (visible.isEqualNode(desired)) return;
  if (visible.nodeName !== desired.nodeName) {
    visible.replaceWith(desired);
    return;
  }
  if (visible.nodeType === 3) {
    visible.data = desired.data;
    return;
  }
  for (const name of ['class', 'title']) {
    const value = desired.getAttribute(name);
    if (value === null) visible.removeAttribute(name);
    else if (visible.getAttribute(name) !== value) visible.setAttribute(name, value);
  }
  const children = Array.from(desired.childNodes);
  children.forEach((child, index) => {
    const current = visible.childNodes[index];
    if (current) updateCell(current, child);
    else visible.append(child);
  });
  while (visible.childNodes.length > children.length) visible.lastChild.remove();
}

// A quote refresh can land during a pointer click. Reuse the published symbol and
// its unchanged controls so that a click can finish on the original list row.
export function reconcileCandidateButtons(list, rendered) {
  const previous = new Map(Array.from(list.children)
    .filter(button => button.dataset.candidateRow === 'true')
    .map(button => [button.dataset.symbol, button]));
  let next = list.firstElementChild;
  for (const candidate of rendered) {
    const button = previous.get(candidate.dataset.symbol);
    let row = candidate;
    if (button && button.children.length === candidate.children.length) {
      row = button;
      if (row.className !== candidate.className) row.className = candidate.className;
      if (row.title !== candidate.title) row.title = candidate.title;
      row.onclick = candidate.onclick;
      Array.from(candidate.children).forEach((cell, index) => updateCell(row.children[index], cell));
    }
    if (next !== row) list.insertBefore(row, next);
    next = row.nextElementSibling;
  }
  while (next) {
    const stale = next;
    next = stale.nextElementSibling;
    stale.remove();
  }
}

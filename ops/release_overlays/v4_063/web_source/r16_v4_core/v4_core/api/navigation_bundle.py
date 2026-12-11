"""Reproduce the owner-only navigation update over the sealed 9A bundle."""

from dataclasses import dataclass
from hashlib import sha256

BASE_SHA256 = "045c3fe78219edad88079e85afc7df246171941b2b0bfe3972abaac77414341f"


@dataclass(frozen=True)
class NavigationBundle:
    path: str
    sha256: str
    body: bytes
    index: str


_REFRESH_TIMER = """function Kt(){In()}
let navigationTimer;
function scheduleNavigationRefresh(){
  const dayMs = 24 * 60 * 60_000;
  const shanghaiOffsetMs = 8 * 60 * 60_000;
  const untilMidnight = dayMs - ((Date.now() + shanghaiOffsetMs) % dayMs);
  navigationTimer = setTimeout(() => {
    void In();
    scheduleNavigationRefresh();
  }, Math.min(60_000, untilMidnight));
}
"""

_PATCHES = (
    ("const de=R.value,Ae=is(ye);", """const de=R.value,Ae=is(ye);
const navigationChanged =
  D.value.navigation_date !== ye.navigation_date ||
  D.value.calendar_generation !== ye.calendar_generation ||
  D.value.display_generation !== ye.display_generation;
"""),
    ("const Ce=_.value!==be||de!==Ae;", "const Ce=_.value!==be||de!==Ae||navigationChanged;"),
    ("function Kt(){In()}", _REFRESH_TIMER),
    ('document.addEventListener("visibilitychange",Kt);try{const ne=await fetch("/api/v1/runs/date-list")',
     'document.addEventListener("visibilitychange",Kt);scheduleNavigationRefresh();'
     'try{const ne=await fetch("/api/v1/runs/date-list",{cache:"no-store"})'),
    ('document.removeEventListener("visibilitychange",Kt),i+=1',
     'document.removeEventListener("visibilitychange",Kt),clearTimeout(navigationTimer),X+=1,i+=1'),
    ("async function Ye(O=_.value,P){if(!O)return;const ne=R.value,_e=O===ie&&ne===Y,",
     """let loadedDisplayGeneration;
async function Ye(O=_.value,P){if(!O)return;
const displayGeneration=D.value.display_generation;
const ne=R.value,_e=O===ie&&ne===Y&&displayGeneration===loadedDisplayGeneration,"""),
    ("be=()=>de===L&&Ae===_.value&&ne===R.value",
     "be=()=>de===L&&Ae===_.value&&ne===R.value&&displayGeneration===D.value.display_generation"),
    ("ie=Ae,Y=ne", "ie=Ae,Y=ne,loadedDisplayGeneration=displayGeneration"),
)


def build_navigation_bundle(base: bytes, index_bytes: bytes, script_path: str, index_sha256: str) -> NavigationBundle:
    if sha256(base).hexdigest() != BASE_SHA256:
        raise ValueError("ACT032_NAVIGATION_BASE_SHA_MISMATCH")
    if sha256(index_bytes).hexdigest() != index_sha256:
        raise ValueError("ACT032_NAVIGATION_INDEX_SHA_MISMATCH")
    source = base.decode("utf-8")
    index = index_bytes.decode("utf-8")
    for original, replacement in _PATCHES:
        if source.count(original) != 1:
            raise ValueError("ACT032_NAVIGATION_PATCH_ANCHOR_MISMATCH")
        source = source.replace(original, replacement, 1)
    body = source.encode("utf-8")
    digest = sha256(body).hexdigest()
    path = f"/assets/main-navigation-{digest[:16]}.js"
    source_attr = f'src="{script_path}"'
    if index.count(source_attr) != 1:
        raise ValueError("ACT032_NAVIGATION_ENTRY_MISMATCH")
    return NavigationBundle(path, digest, body, index.replace(source_attr, f'src="{path}"', 1))

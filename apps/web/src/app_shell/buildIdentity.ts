export const loadedFrontendScript = new URL(import.meta.url).pathname;

function isSha256(value: unknown): value is string {
  return typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
}

export function frontendBuildIdentity(loadedScript: string, payload: unknown) {
  const source = payload as Record<string, unknown> | null;
  const filename = loadedScript.split("/").at(-1) || "未知脚本";
  if (!source || source.status !== "VERIFIED" || typeof source.script_path !== "string"
      || !/^[/]assets[/][A-Za-z0-9_.-]+[.]js$/.test(source.script_path)
      || !isSha256(source.bundle_sha256) || !isSha256(source.api_manifest_sha256)
      || typeof source.api_release_id !== "string" || !/^[a-f0-9]{12}$/.test(source.api_release_id)
      || (source.release_manifest_sha256 !== undefined && source.release_manifest_sha256 !== source.api_manifest_sha256)
      || (source.candidate_commit_sha !== undefined && (typeof source.candidate_commit_sha !== "string"
        || !/^[a-f0-9]{40}$/.test(source.candidate_commit_sha) || !source.candidate_commit_sha.startsWith(source.api_release_id)))) {
    return { status: "CANNOT_CONFIRM", message: `前端发布身份待确认 · ${filename}`, manifestSha: null };
  }
  if (loadedScript !== source.script_path) {
    return {
      status: "MISMATCH",
      message: `前端版本与服务端不一致，请刷新页面 · 当前 ${filename} · 服务端 ${source.script_path.split("/").at(-1)}`,
      manifestSha: null,
    };
  }
  return {
    status: "VERIFIED",
    message: `已核验发布 ${source.api_release_id} · ${filename} · 静态封印 SHA-256 ${source.api_manifest_sha256.slice(0, 12)}`,
    manifestSha: source.api_manifest_sha256,
  };
}

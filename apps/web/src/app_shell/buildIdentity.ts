export type FrontendBuildIdentity = {
  status: string;
  candidate_commit_sha?: string;
  release_manifest_sha256?: string;
};

export function buildLabel(build?: FrontendBuildIdentity): string {
  if (!build) return "V4 · 正在确认";
  const sha = build.candidate_commit_sha;
  if (build.status !== "VERIFIED" || !sha || !/^[a-f0-9]{40}$/.test(sha)) return "V4 · CANNOT_CONFIRM";
  return `V4 · VERIFIED · ${sha.slice(0, 8)}`;
}

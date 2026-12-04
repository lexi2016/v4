import { describe, expect, it } from "vitest";
import { frontendBuildIdentity } from "./buildIdentity";

const script = "/assets/index-example.js";
const manifest = "a".repeat(64);
const release = {
  status: "VERIFIED", script_path: script, bundle_sha256: "b".repeat(64),
  api_manifest_sha256: manifest, release_manifest_sha256: manifest,
  api_release_id: "c".repeat(12), candidate_commit_sha: "c".repeat(40),
};

describe("active frontend release identity", () => {
  it("shows the verified seal for the script running in this page", () => {
    const identity = frontendBuildIdentity(script, release);
    expect(identity).toMatchObject({ status: "VERIFIED", manifestSha: manifest });
    expect(identity.message).toContain(release.api_release_id);
    expect(identity.message).toContain("静态封印 SHA-256");
  });

  it("withholds the release seal on script and manifest identity mismatches", () => {
    expect(frontendBuildIdentity("/assets/old.js", release)).toMatchObject({
      status: "MISMATCH", manifestSha: null,
    });
    for (const invalid of [null, { ...release, api_release_id: "CANNOT_CONFIRM" },
        { ...release, release_manifest_sha256: "d".repeat(64) }]) {
      expect(frontendBuildIdentity(script, invalid)).toMatchObject({
        status: "CANNOT_CONFIRM", manifestSha: null,
      });
    }
  });
});

const { execFileSync } = require("child_process");
const path = require("path");

function listSignIdentities() {
  if (process.env.CODESK_SIGN_IDENTITY) {
    return [process.env.CODESK_SIGN_IDENTITY];
  }
  const found = [];
  try {
    const out = execFileSync("security", ["find-identity", "-v", "-p", "codesigning"], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    });
    const lines = out.split("\n");
    for (const prefix of ["Apple Development:", "Developer ID Application:", "CoDesk Local Dev"]) {
      for (const ln of lines) {
        if (ln.includes(prefix)) {
          const match = ln.match(/"([^"]+)"/);
          if (match && !found.includes(match[1])) found.push(match[1]);
        }
      }
    }
  } catch (_) {}
  found.push("-");
  return found;
}

exports.default = async function afterPack(context) {
  if (context.electronPlatformName !== "darwin") return;
  const appPath = path.join(
    context.appOutDir,
    `${context.packager.appInfo.productFilename}.app`
  );
  for (const identity of listSignIdentities()) {
    try {
      const args = identity === "-"
        ? ["--force", "--deep", "--sign", "-", appPath]
        : ["--force", "--sign", identity, appPath];
      console.log(`[afterPack] signing ${appPath} with identity: ${identity}`);
      execFileSync("codesign", args, { stdio: "inherit" });
      return;
    } catch (_) {
      console.warn(`[afterPack] signing with ${identity} failed, trying fallback...`);
    }
  }
};

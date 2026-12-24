#!/usr/bin/env bash
set -euo pipefail

# Install pinned, SHA-256-verified veraPDF greenfield for PDF/UA-1 CI checks.
VERAPDF_VERSION="1.28.2"
VERAPDF_URL="https://software.verapdf.org/rel/1.28/verapdf-greenfield-${VERAPDF_VERSION}-installer.zip"
VERAPDF_SHA256="d1693a5f0bf0997180f6d97e8a5568b0cf39e27eee338d439c8adb58435c1e89"

INSTALL_DIR="${1:-${HOME}/.local/verapdf}"
WORK_BASE="${RUNNER_TEMP:-${TMPDIR:-/tmp}}"
TMP_DIR="$(mktemp -d "${WORK_BASE%/}/verapdf-install-XXXXXX")"
trap 'rm -rf "${TMP_DIR}"' EXIT

ZIP_PATH="${TMP_DIR}/verapdf.zip"
echo "Downloading veraPDF ${VERAPDF_VERSION}..."
curl -fsSL "${VERAPDF_URL}" -o "${ZIP_PATH}"

if command -v sha256sum >/dev/null 2>&1; then
  ACTUAL_SHA="$(sha256sum "${ZIP_PATH}" | awk '{print $1}')"
elif command -v shasum >/dev/null 2>&1; then
  ACTUAL_SHA="$(shasum -a 256 "${ZIP_PATH}" | awk '{print $1}')"
else
  echo "ERROR: neither sha256sum nor shasum is available to verify veraPDF." >&2
  exit 1
fi

if [ "${ACTUAL_SHA}" != "${VERAPDF_SHA256}" ]; then
  echo "ERROR: veraPDF SHA-256 mismatch! expected=${VERAPDF_SHA256} actual=${ACTUAL_SHA}" >&2
  exit 1
fi
echo "SHA-256 verified: ${ACTUAL_SHA}"

if ! command -v java >/dev/null 2>&1; then
  echo "ERROR: java runtime is required to install and run veraPDF." >&2
  exit 1
fi

unzip -q "${ZIP_PATH}" -d "${TMP_DIR}/unpacked"
INSTALLER_JAR="$(find "${TMP_DIR}/unpacked" -maxdepth 3 -name 'verapdf-izpack-installer-*.jar' | head -n 1)"
if [ -z "${INSTALLER_JAR}" ]; then
  echo "ERROR: veraPDF installer jar not found in archive." >&2
  exit 1
fi

mkdir -p "${INSTALL_DIR}"
XML_PATH="${TMP_DIR}/auto-install.xml"
cat > "${XML_PATH}" <<EOF
<AutomatedInstallation langpack="eng">
  <com.izforge.izpack.panels.htmlhello.HTMLHelloPanel id="welcome"/>
  <com.izforge.izpack.panels.target.TargetPanel id="install_dir">
    <installpath>${INSTALL_DIR}</installpath>
  </com.izforge.izpack.panels.target.TargetPanel>
  <com.izforge.izpack.panels.packs.PacksPanel id="sdk_pack_select">
    <pack index="0" name="veraPDF GUI" selected="false"/>
    <pack index="1" name="veraPDF Mac and *nix Scripts" selected="true"/>
    <pack index="2" name="veraPDF Corpus and Validation" selected="false"/>
    <pack index="3" name="veraPDF Documentation" selected="false"/>
    <pack index="4" name="veraPDF Sample Plugins" selected="false"/>
  </com.izforge.izpack.panels.packs.PacksPanel>
  <com.izforge.izpack.panels.install.InstallPanel id="install"/>
  <com.izforge.izpack.panels.finish.FinishPanel id="finish"/>
</AutomatedInstallation>
EOF

java -jar "${INSTALLER_JAR}" "${XML_PATH}" >/dev/null
chmod +x "${INSTALL_DIR}/verapdf"
"${INSTALL_DIR}/verapdf" --version

if [ -n "${GITHUB_PATH:-}" ]; then
  echo "${INSTALL_DIR}" >> "${GITHUB_PATH}"
fi
echo "${INSTALL_DIR}"

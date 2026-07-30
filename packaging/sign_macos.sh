#!/usr/bin/env bash
#
# Sign the built .app: ad-hoc when no certificate is configured, properly when
# one is.
#
# The branch lives here rather than in workflow `if:` expressions so the same
# command works locally, and so adding secrets later changes nothing else.
#
#   packaging/sign_macos.sh dist/saveme.app
#
# Optional secrets, all read from the environment:
#   MACOS_CERTIFICATE_P12       base64 of a Developer ID Application .p12
#   MACOS_CERTIFICATE_PASSWORD  its password
#   MACOS_SIGN_IDENTITY         e.g. "Developer ID Application: Name (TEAMID)"
#   MACOS_NOTARY_KEY_P8         base64 of an App Store Connect API key
#   MACOS_NOTARY_KEY_ID
#   MACOS_NOTARY_ISSUER_ID
set -euo pipefail

APP="${1:?usage: sign_macos.sh <path to .app>}"
[ -d "$APP" ] || { echo "no such bundle: $APP" >&2; exit 1; }

# Nested executables must be signed before the bundle that contains them.
sign_inner() {
  local identity="$1"; shift
  find "$APP/Contents" -type f \
    \( -perm -u+x -o -name '*.dylib' -o -name '*.so' \) -print0 |
    while IFS= read -r -d '' file; do
      codesign --force "$@" -s "$identity" "$file" 2>/dev/null || true
    done
}

if [ -z "${MACOS_CERTIFICATE_P12:-}" ]; then
  echo "No signing certificate configured -> ad-hoc signature."
  echo "Apple Silicon refuses to execute an unsigned arm64 binary at all, so"
  echo "this is the minimum that produces a runnable app. Users still have to"
  echo "clear the quarantine flag; see the README."
  sign_inner -
  codesign --force --deep -s - "$APP"
  codesign --verify --verbose=2 "$APP"
  exit 0
fi

echo "Signing with a Developer ID certificate."
KEYCHAIN="${RUNNER_TEMP:-/tmp}/saveme-build.keychain-db"
KEYCHAIN_PASSWORD="$(uuidgen)"
CERT="${RUNNER_TEMP:-/tmp}/saveme-cert.p12"

cleanup() { rm -f "$CERT" "${RUNNER_TEMP:-/tmp}/saveme-notary.p8"; }
trap cleanup EXIT

security create-keychain -p "$KEYCHAIN_PASSWORD" "$KEYCHAIN"
security set-keychain-settings -lut 21600 "$KEYCHAIN"
security unlock-keychain -p "$KEYCHAIN_PASSWORD" "$KEYCHAIN"
echo "$MACOS_CERTIFICATE_P12" | base64 --decode > "$CERT"
security import "$CERT" -k "$KEYCHAIN" -P "${MACOS_CERTIFICATE_PASSWORD:-}" -T /usr/bin/codesign
security set-key-partition-list -S apple-tool:,apple:,codesign: -s \
  -k "$KEYCHAIN_PASSWORD" "$KEYCHAIN" > /dev/null
security list-keychains -d user -s "$KEYCHAIN" login.keychain-db

IDENTITY="${MACOS_SIGN_IDENTITY:?MACOS_SIGN_IDENTITY must be set alongside the certificate}"
ENTITLEMENTS="$(dirname "$0")/entitlements.plist"

sign_inner "$IDENTITY" --timestamp --options runtime --entitlements "$ENTITLEMENTS"
codesign --force --deep --timestamp --options runtime \
  --entitlements "$ENTITLEMENTS" -s "$IDENTITY" "$APP"
codesign --verify --strict --verbose=2 "$APP"

if [ -n "${MACOS_NOTARY_KEY_P8:-}" ]; then
  NOTARY_KEY="${RUNNER_TEMP:-/tmp}/saveme-notary.p8"
  echo "$MACOS_NOTARY_KEY_P8" | base64 --decode > "$NOTARY_KEY"
  ditto -c -k --keepParent "$APP" "${RUNNER_TEMP:-/tmp}/notarize.zip"
  xcrun notarytool submit "${RUNNER_TEMP:-/tmp}/notarize.zip" \
    --key "$NOTARY_KEY" \
    --key-id "${MACOS_NOTARY_KEY_ID:?}" \
    --issuer "${MACOS_NOTARY_ISSUER_ID:?}" \
    --wait --timeout 30m
  # Stapling is what lets the app open offline without a Gatekeeper round trip.
  xcrun stapler staple "$APP"
  xcrun stapler validate "$APP"
else
  echo "No notary key -> signed but not notarized; Gatekeeper will still warn."
fi

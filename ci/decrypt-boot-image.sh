#!/bin/bash
# Unpack the encrypted CI artifact.
#
# The build encrypts boot.img and kernel.macho.gz with a random 256-bit key, then encrypts that key with
# the RSA public key in ci/boot-image-recipient.pem. Only the matching private key opens it, and that key
# is not in this repository - it is handed over once, out of band.
#
# usage: ci/decrypt-boot-image.sh <recipient.key> <artifact-dir> <output-dir>
#
# <artifact-dir> is the downloaded "fuxi-boot-image-encrypted-<attempt>" directory.
set -euo pipefail

if [ $# -ne 3 ]; then
    sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
fi

key="$1"
artifact="$2"
output="$3"

for f in "$key" "$artifact/boot.key.enc" "$artifact/boot.img.enc" "$artifact/kernel.macho.gz.enc"; do
    [ -f "$f" ] || { echo "$f is missing" >&2; exit 1; }
done

openssl="${OPENSSL:-openssl}"
# macOS ships shasum, most Linux distributions ship sha256sum; the build writes the macOS flavour.
if command -v shasum >/dev/null 2>&1; then
    sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
else
    sha() { sha256sum "$1" | cut -d' ' -f1; }
fi
mkdir -p "$output"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# The key first: everything else is encrypted with it, so a wrong private key fails here rather than
# half-way through a 100 MiB decrypt.
"$openssl" pkeyutl -decrypt -inkey "$key" \
    -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 \
    -in "$artifact/boot.key.enc" -out "$work/boot.key"

for name in boot.img kernel.macho.gz; do
    "$openssl" enc -d -aes-256-cbc -pbkdf2 -iter 200000 -salt \
        -in "$artifact/$name.enc" -out "$output/$name" -pass "file:$work/boot.key"

    # The build published a digest of the plaintext next to each ciphertext; a decrypt that produced
    # something else is a wrong key or a truncated download, and both are worth stopping for.
    want="$(cut -d' ' -f1 "$artifact/$name.sha256")"
    got="$(sha "$output/$name")"
    if [ "$want" != "$got" ]; then
        echo "$name does not match its published digest" >&2
        echo "  published $want" >&2
        echo "  decrypted $got" >&2
        exit 1
    fi
    echo "$name  $got"
done

cp "$artifact/payload.json" "$output/" 2>/dev/null || true
echo "unpacked into $output"

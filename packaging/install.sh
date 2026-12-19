#!/bin/bash
# Offline install on a fresh, trusted Debian guest or machine.
set -euo pipefail
cd -- "$(dirname -- "$(realpath -- "$0")")"
if [[ ${1:-} == --check ]]; then
    mode=check
elif [[ $# == 0 && $EUID == 0 ]]; then
    mode=install
else
    echo 'Run bash install.sh --check to simulate, or bash install.sh from a root console to install.' >&2
    exit 1
fi
. /etc/os-release
[[ $ID == debian && $VERSION_ID == 13 && $(dpkg --print-architecture) == amd64 && -d /run/systemd/system && ! -d /etc/pve ]] ||
    { echo 'Use a Debian 13 amd64 system with systemd inside the guest or on a dedicated machine.' >&2; exit 1; }
sha256sum --quiet -c SHA256SUMS
echo 'Offline files verified.'
temp=$(mktemp -d /tmp/couch-pups.XXXXXXXX)
trap 'rm -rf -- "$temp"' EXIT
mkdir "$temp/lists" "$temp/repo"
# APT sees a single private, temporary file repository. Only stage listed packages.
cp Packages "$temp/repo/"
while read -r hash file; do
    if [[ "$file" =~ ^pool/[a-z0-9.+-]+\.deb$ ]]; then
        cp "$file" "$temp/repo/"
    fi
done < SHA256SUMS
chmod 755 "$temp" "$temp/repo"
chmod 644 "$temp/repo/"*
printf 'deb [trusted=yes] file:%s/repo ./\n' "$temp" > "$temp/offline.list"
settings=(-o "Dir::Etc::sourcelist=$temp/offline.list" -o Dir::Etc::sourceparts=-
          -o "Dir::State::lists=$temp/lists" -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache=
          -o Acquire::Languages=none -o Acquire::Retries=0 -o APT::Get::List-Cleanup=0)
apt-get "${settings[@]}" update -qq
if [[ $mode == check ]]; then
    apt-get "${settings[@]}" --no-remove --no-install-recommends --simulate install couch-pups-nvr
    echo 'Offline dependency check passed. Nothing installed.'
    exit
fi
apt-get "${settings[@]}" --no-remove --no-install-recommends install couch-pups-nvr
echo 'From the recorder root console, run couch-pups-nvr setup for LAN access.'

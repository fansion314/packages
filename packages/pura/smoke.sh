#!/usr/bin/env bash
# Check the staged package on native Arch CI without installing it.
set -euo pipefail

fail() {
  printf 'pura smoke: %s\n' "$*" >&2
  exit 1
}

[[ ${CI:-} == true && $(uname -sm) == 'Linux x86_64' ]] || fail 'native Arch x86_64 CI required'
[[ $# == 2 && $1 == /* && -f $1 && $2 == /* && -d $2 ]] || fail 'usage: smoke.sh /absolute/package.pkg.tar.zst /absolute/source'
archive=$1
source_dir=$2
export LC_ALL=C

stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
bsdtar -xOf "$archive" .PKGINFO > "$stage/pkginfo"
pkgname=$(sed -n 's/^pkgname = //p' "$stage/pkginfo")
pkgver=$(sed -n 's/^pkgver = //p' "$stage/pkginfo")
case "$pkgname" in
  pura) other=pura-bin; provides= ;;
  pura-bin) other=pura; provides="pura=${pkgver%-*}" ;;
  *) fail "unexpected package name: $pkgname" ;;
esac
grep -Fxq 'arch = x86_64' "$stage/pkginfo"
grep -Fxq 'depend = pacman' "$stage/pkginfo"
grep -Fxq 'depend = git' "$stage/pkginfo"
grep -Eq '^depend = libalpm\.so=[0-9]+-64$' "$stage/pkginfo"
[[ $(sed -n 's/^conflict = //p' "$stage/pkginfo") == "$other" ]]
[[ $(sed -n 's/^provides = //p' "$stage/pkginfo") == "$provides" ]]
! grep -q '^replaces = ' "$stage/pkginfo" || fail 'unexpected package replacement'

payload="$stage/payload"
mkdir "$payload"
bsdtar -xf "$archive" -C "$payload" --exclude='.BUILDINFO' --exclude='.MTREE' --exclude='.PKGINFO'

man=usr/share/man/man8/pura.8
if [[ -f $payload/$man.gz ]]; then
  man+=.gz
  gzip -dc "$payload/$man" | cmp "$source_dir/man/pura.8" -
else
  cmp "$source_dir/man/pura.8" "$payload/$man"
fi

expected=(usr/bin/pura "$man" usr/share/bash-completion/completions/pura
          usr/share/zsh/site-functions/_pura usr/share/fish/vendor_completions.d/pura.fish
          usr/share/doc/pura/pura.conf "usr/share/licenses/$pkgname/LICENSE")
for po in "$source_dir"/po/*.po; do
  language=${po##*/}
  catalog="usr/share/locale/${language%.po}/LC_MESSAGES/pura.mo"
  msgunfmt -o /dev/null "$payload/$catalog"
  expected+=("$catalog")
done
printf '%s\n' "${expected[@]}" | sort > "$stage/expected"
(cd "$payload" && find . ! -type d -print | sed 's|^\./||' | sort) > "$stage/actual"
diff -u "$stage/expected" "$stage/actual"
for file in "${expected[@]}"; do
  [[ -s $payload/$file && -f $payload/$file && ! -L $payload/$file ]] || fail "invalid payload member: $file"
done

cmp "$source_dir/pura.conf" "$payload/usr/share/doc/pura/pura.conf"
cmp "$source_dir/LICENSE" "$payload/usr/share/licenses/$pkgname/LICENSE"
bash_completion="$payload/usr/share/bash-completion/completions/pura"
zsh_completion="$payload/usr/share/zsh/site-functions/_pura"
bash -O extglob -n "$bash_completion"
grep -Fxq 'complete -F _pura pura' "$bash_completion"
grep -Fxq '#compdef pura' "$zsh_completion"
grep -Fq '/paru/packages.aur' "$zsh_completion"
cmp "$source_dir/completions/fish" "$payload/usr/share/fish/vendor_completions.d/pura.fish"

binary="$payload/usr/bin/pura"
[[ -x $binary ]]
cmp "$source_dir/target/release/pura" "$binary"
readelf -dW "$binary" > "$stage/dynamic"
ldd "$binary" > "$stage/ldd"
cat "$stage/ldd"
! grep -Eq '\((RPATH|RUNPATH)\)' "$stage/dynamic" || fail 'unexpected runtime library search path'
! grep -Fq 'not found' "$stage/ldd" || fail 'unresolved shared libraries'
for library in libalpm libssl libcrypto; do
  grep -Eq "\(NEEDED\).*\[${library}\.so\.[0-9]+\]" "$stage/dynamic"
  grep -Eq "^[[:space:]]+${library}\.so\.[0-9]+ => /(usr/)?lib/" "$stage/ldd"
done

export PATH=/usr/bin:/bin HOME="$stage/home" PARU_CONF="$stage/paru.conf"
export XDG_CONFIG_HOME="$HOME/config" XDG_CACHE_HOME="$HOME/cache" XDG_STATE_HOME="$HOME/state"
export LOCALE_DIR="$payload/usr/share/locale"
unset AURDEST PARU_DEBUG
mkdir -p "$HOME" "$stage/db/local" "$stage/root"
printf '[options]\n' > "$PARU_CONF"
printf '[options]\nRootDir = %s/root\nDBPath = %s/db\nArchitecture = x86_64\n' "$stage" "$stage" > "$stage/pacman.conf"
cp "$source_dir/testdata/db/local/ALPM_DB_VERSION" "$stage/db/local/"
cp -R "$source_dir/testdata/db/local/pacman-5.2.2-3" "$stage/db/local/"

version=$(timeout 15s "$binary" --version)
[[ $version == "pura v${pkgver%-*} +git - libalpm v"* ]] || fail "unexpected version: $version"
printf '%s\n' "$version"
timeout 15s "$binary" --help > "$stage/help"
grep -Fxq '    pura <operation> [...]' "$stage/help"
query=$(timeout 15s "$binary" --config "$stage/pacman.conf" -Q pacman)
[[ $query == 'pacman 5.2.2-3' ]] || fail "unexpected local query result: $query"
printf '%s\n' "$query"

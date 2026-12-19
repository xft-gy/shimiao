#!/bin/zsh -f
# Prefer existing runtimes. No global install or changes to shell configuration.
set -eu
umask 077
cd "${0:A:h}"
runtime=.cache/shimiao-python-3.12.16
valid_python() {
  [[ -x "$1" ]] && "$1" -I -B -c 'import sys, venv, ensurepip, ssl; sys.exit(not ((3,10)<=sys.version_info[:2]<=(3,13)))' >/dev/null 2>&1
}
for candidate in .venv/bin/python "$runtime/bin/python3" \
    ${commands[python3.12]:-} ${commands[python3.11]:-} ${commands[python3]:-} \
    /opt/homebrew/bin/python3{.12,.11,} /usr/local/bin/python3{.12,.11,} \
    "$HOME"/.local/share/uv/python/cpython-3.1[12]-macos-*/bin/python3(N); do
  # /usr/bin/python3 may be an Apple developer tools installer stub.
  [[ "$candidate" != /usr/bin/python3 ]] || /usr/bin/xcode-select -p >/dev/null 2>&1 || continue
  if valid_python "$candidate"; then
    exec "$candidate" -EsB setup_auto.py "$@"
  fi
done
# https://github.com/astral-sh/python-build-standalone/releases/download/20261215/SHA256SUMS
case "$(/usr/bin/uname -m)" in
  arm64) arch=aarch64; sha=608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255;;
  x86_64) arch=x86_64; sha=c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995;;
  *) print -u2 "请先安装适合这台电脑的 Python 3.12，再重新打开本文件。"; exit 1;;
esac
print "未找到合适的 Python。正在为拾秒下载独立运行环境，文件只放在项目的 .cache 里。"
url="https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-${arch}-apple-darwin-install_only_stripped.tar.gz"
[[ ! -L .cache && ! -e "$runtime" && ! -L "$runtime" ]] || {
  print -u2 "已有运行环境不可用。请将拾秒重新解压到一个新文件夹后再试。"; exit 1
}
mkdir -p .cache
stage=$(/usr/bin/mktemp -d .cache/bootstrap.XXXXXXXX)
trap '/bin/rm -rf -- "$stage"' EXIT
/usr/bin/curl -qfL --proto '=https' --proto-redir '=https' --connect-timeout 20 --max-time 600 --retry 2 -o "$stage/python.tgz" "$url" || {
  print -u2 "运行环境下载失败。请检查网络后重新打开，或安装 Python 3.12 再试。"; exit 1
}
print -r -- "$sha  $stage/python.tgz" | /usr/bin/shasum -a 256 -c - || {
  print -u2 "运行环境未通过校验，已停止。请检查网络后重试。"; exit 1
}
/usr/bin/tar -xzf "$stage/python.tgz" -C "$stage"
valid_python "$stage/python/bin/python3" || { print -u2 "运行环境无法启动，请安装 Python 3.12 再试。"; exit 1; }
mv "$stage/python" "$runtime"
/bin/rm -rf -- "$stage"
trap - EXIT
exec "$runtime/bin/python3" -EsB setup_auto.py "$@"

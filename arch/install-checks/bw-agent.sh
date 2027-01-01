# Invoked by arch/test-install.sh after installing bw-agent.
binary=/usr/bin/bw-agent
policy=/usr/share/polkit-1/actions/world.fansionia.bw-agent.policy
[[ $(pacman -Qqo "$binary") == bw-agent && $(pacman -Qqo "$policy") == bw-agent ]]
[[ -s "$policy" ]]
installed=$(pacman -Q bw-agent)
expected=$(pacman -Sl fansionia | awk '$2 == "bw-agent" { print $2 " " $3 }')
[[ "$installed" == "$expected" ]]

work=$(mktemp -d /tmp/bw-agent-check.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
bw_cli() {
  env -i HOME="$work" PATH=/usr/bin timeout 10s "$binary" --data-dir "$work/data" "$@"
}
version=${installed#bw-agent }
reported=$(bw_cli --version)
[[ "$reported" == "bw-agent ${version%-*}" ]]
socket=$(bw_cli agent env --shell bash)
[[ "$socket" == "export SSH_AUTH_SOCK='$work/data/run/agent.sock';" ]]

# Invoked by arch/test-install.sh after installing pura.
[[ $(pacman -Qqo /usr/bin/pura) == pura ]]
pura_release=$(pacman -Q pura | cut -d ' ' -f2)
useradd -m pura-check
runuser -u pura-check -- timeout 30s /usr/bin/pura --version | grep -F -- "pura v${pura_release%-*} "

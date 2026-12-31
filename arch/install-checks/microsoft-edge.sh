# Invoked by arch/test-install.sh after installing microsoft-edge.
edge_launcher=/usr/bin/microsoft-edge-stable
test "$(pacman -Qqo "$edge_launcher")" = microsoft-edge
edge_version=$(pacman -Q microsoft-edge)
edge_version=${edge_version#microsoft-edge }
"$edge_launcher" --version | grep -F -- "${edge_version%-*}"

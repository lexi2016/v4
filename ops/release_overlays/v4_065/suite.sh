set -eu
for mode in before race after full matrix; do
    bash run.sh "$1" "$mode"
    echo "$mode exit=$?"
done

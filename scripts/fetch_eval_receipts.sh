#!/usr/bin/env bash
# Fetch fifty real receipts (ICDAR 2019 SROIE, test split) into eval/golden/ — LOCAL ONLY, never committed.
#
# The Hugging Face mirror (jsdnrs/ICDAR2019-SROIE) labels them CC-BY-4.0, but the original competition data is
# distributed after registration and we could not verify a licence that allows republishing them, so they stay
# out of this public repository (eval/golden/ is gitignored; scripts/verify_eval_dataset.py refuses them in the
# committed benchmark). Every teammate gets the same fifty cases by running this script. Needs curl and jq.
# A fresh manifest is fetched each time because the mirror's image links are short-lived.
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
golden="$root/eval/golden"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

curl --fail --silent --show-error --location \
  'https://datasets-server.huggingface.co/rows?dataset=jsdnrs%2FICDAR2019-SROIE&config=default&split=test&offset=0&length=50' \
  --output "$tmp/rows.json"

receipt_template='{"name":"Receipt","document_type":"receipt","instructions":"A point-of-sale receipt. Use null when a field is not printed on the document.","fields":[{"key":"receipt_number","type":"string","description":"Receipt, bill, or invoice number as printed."},{"key":"transaction_date","type":"date","description":"Date of the purchase.","required":true},{"key":"currency","type":"currency","description":"Currency of the total; null if not printed."},{"key":"vendor","type":"object","description":"Merchant issuing the receipt.","required":true,"fields":[{"key":"name","type":"string","description":"Merchant name.","required":true},{"key":"address","type":"string","description":"Merchant address as one line."}]},{"key":"total","type":"money","description":"Total charged or paid.","required":true}],"rules":[],"review_policy":{"require_review_on":["validation_error","missing_required"]}}'

for index in $(seq 0 49); do
  if [ "$index" = 0 ]; then case_name='09-real-sroie-tax-invoice'; elif [ "$index" = 1 ]; then case_name='10-real-sroie-cash-bill'; else case_name=$(printf 'real-sroie-receipt-%02d' "$((index + 1))"); fi
  case_dir="$golden/$case_name"
  mkdir -p "$case_dir"
  image_url=$(jq -r ".rows[$index].row.image.src" "$tmp/rows.json")
  curl --fail --silent --show-error --location "$image_url" --output "$case_dir/document.jpg"
  printf '%s\n' "$receipt_template" > "$case_dir/template.json"
  jq '.rows['"$index"'].row.entities | {receipt_number: null, transaction_date: (.date | split("/") | "\(.[2])-\(.[1])-\(.[0])"), currency: null, vendor: {name: .company, address: .address}, total: (.total | gsub("[^0-9.-]"; "") | tonumber)}' "$tmp/rows.json" > "$case_dir/expected.json"
  jq -n --arg key "$(jq -r ".rows[$index].row.key" "$tmp/rows.json")" '{source_dataset:"ICDAR2019 SROIE",source_repository:"https://huggingface.co/datasets/jsdnrs/ICDAR2019-SROIE",licence:"CC-BY-4.0",split:"test",record_key:$key,attribution:"Huang et al. (2019), via the jsdnrs/ICDAR2019-SROIE CC-BY-4.0 distribution.",annotation_scope:"company, date, address, and total come from source entities; receipt_number is deliberately null unless it was independently transcribed."}' > "$case_dir/source.json"
done

(cd "$root" && uv run python scripts/normalize_sroie_dates.py "$golden")

echo "Installed fifty SROIE receipt fixtures in $golden (local only)."
(cd "$root" && uv run python scripts/verify_eval_dataset.py --local "$golden")

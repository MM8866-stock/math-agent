"""Analyze MinerU output structure for Task 0 Spike."""
import json

CL_PATH = "mineru_extracted/8343c9be-7cd6-4ef1-856b-d7c37ef21ad3_content_list_v2.json"
MODEL_PATH = "mineru_extracted/8343c9be-7cd6-4ef1-856b-d7c37ef21ad3_model.json"

with open(CL_PATH, "r", encoding="utf-8") as f:
    cl = json.load(f)

with open(MODEL_PATH, "r", encoding="utf-8") as f:
    model = json.load(f)

print(f"=== content_list_v2.json ===")
print(f"Type: {type(cl).__name__}")
if isinstance(cl, list):
    if isinstance(cl[0], list):
        print(f"Outer list length (pages): {len(cl)}")
        for i, page in enumerate(cl):
            types = {}
            for b in page:
                t = b.get("type", "unknown")
                types[t] = types.get(t, 0) + 1
            print(f"  Page {i}: {len(page)} blocks - {types}")
    else:
        print(f"Single list, {len(cl)} blocks")

print(f"\n=== model.json ===")
print(f"Type: {type(model).__name__}")
if isinstance(model, list):
    if isinstance(model[0], list):
        print(f"Outer list length (pages): {len(model)}")
        # Show first block of first page
        first = model[0][0]
        print(f"First block sample: {json.dumps(first, ensure_ascii=False, indent=2)}")
    else:
        print(f"Single list, {len(model)} blocks")

# Check block types across all pages in model.json
all_types = set()
if isinstance(model, list):
    for page in model:
        if isinstance(page, list):
            for b in page:
                all_types.add(b.get("type", "unknown"))
        else:
            all_types.add(page.get("type", "unknown"))
print(f"\nAll model.json block types: {sorted(all_types)}")

# Check equation_interline structure
print(f"\n=== equation_interline sample ===")
for page in cl:
    for b in page:
        if b.get("type") == "equation_interline":
            print(json.dumps(b, ensure_ascii=False, indent=2)[:500])
            break
    else:
        continue
    break

# Check image block structure
print(f"\n=== image block sample ===")
for page in cl:
    for b in page:
        if b.get("type") == "image":
            print(json.dumps(b, ensure_ascii=False, indent=2)[:500])
            break
    else:
        continue
    break

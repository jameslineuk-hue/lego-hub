import requests
import re
import time
from bs4 import BeautifulSoup
from db_utils import query_db, execute_db

def recover_part_ids(q, search_type='part'):
    """
    Core recovery logic copied from app.py to avoid circular imports or complex refactoring.
    Given a part number or ID, returns a list of {element_id, design_id, part_num, source}
    """
    url = f"https://www.lego.com/en-gb/pick-and-build/pick-a-brick?query={q}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    }
    
    results = []
    
    # 1. Search local DB first
    if search_type == 'part':
        db_matches = query_db("SELECT element_id, design_id, part_num FROM rebrick.elements WHERE part_num = %s", (str(q),))
    else:
        db_matches = query_db("SELECT element_id, design_id, part_num FROM rebrick.elements "
                              "WHERE CAST(element_id AS TEXT) = %s OR design_id = %s", (str(q), str(q)))
    
    for m in db_matches:
        results.append({
            "element_id": m['element_id'],
            "design_id": m['design_id'],
            "part_num": m['part_num'],
            "source": "Local Reference (Rebrick)"
        })
        
    # 2. Scrape Lego.com (Pick a Brick)
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, 'html.parser')
            # Strategy: Find images with "Element" in alt text and look for ID nearby
            for img in soup.find_all('img', alt=re.compile(r'Element \d+')):
                alt_text = img.get('alt', '')
                element_match = re.search(r'Element (\d+)', alt_text)
                if element_match:
                    element_id = element_match.group(1)
                    
                    # Now look for the Design ID nearby.
                    design_id = None
                    p = img.parent
                    for _ in range(10): 
                        if p is None: break
                        text_content = p.get_text(separator=' ')
                        design_match = re.search(r'ID:\s*(\d+)', text_content)
                        if design_match:
                            design_id = design_match.group(1)
                            break
                        p = p.parent
                    
                    if element_id:
                        # Yield the mapping to our search term first, as this is what we are specifically looking for
                        if search_type == 'part':
                            results.append({
                                "element_id": element_id,
                                "design_id": design_id,
                                "part_num": str(q),
                                "source": "Lego Pick a Brick (Current)"
                            })
                            
                        # Also check for alternate canonical number in DB for completeness
                        db_enr = query_db("SELECT part_num FROM rebrick.elements WHERE element_id = %s LIMIT 1", (element_id,), one=True)
                        if db_enr and db_enr.get('part_num') != str(q):
                            results.append({
                                "element_id": element_id,
                                "design_id": design_id,
                                "part_num": db_enr.get('part_num'),
                                "source": "Lego Pick a Brick (Rebrick reference)"
                            })
                        elif not db_enr and search_type != 'part':
                            # If we searched by ID and have no DB info, just add what we have
                            results.append({
                                "element_id": element_id,
                                "design_id": design_id,
                                "part_num": str(q) if search_type == 'part' else None,
                                "source": "Lego Pick a Brick"
                            })
    except Exception as e:
        print(f"  Error scraping for {q}: {e}")

    # Deduplicate
    unique_results = []
    seen = set()
    for r in results:
        eid = str(r['element_id'])
        did = str(r['design_id']) if r['design_id'] else ''
        key = (eid, did)
        if key not in seen:
            unique_results.append(r)
            seen.add(key)
            
    return unique_results

def run_maintenance():
    print("--- STARTING PARTS_ALL MAINTENANCE SYNC ---")
    
    # 1. Read part information from lego_parts
    print("Fetching part information from inventory (lego_parts)...")
    lego_parts = query_db("SELECT part_num, design_num, element_num FROM lego_parts")
    if not lego_parts:
        print("No parts found in lego_parts table.")
        return
        
    total_parts = len(lego_parts)
    print(f"Found {total_parts} inventory records to process.")
    
    stats = {"processed": 0, "added": 0, "existed": 0, "updated": 0, "failed": 0}
    
    for idx, row in enumerate(lego_parts):
        part_num = row['part_num']
        element_num = row['element_num']
        design_num = row['design_num']
        
        stats["processed"] += 1
        print(f"[{idx+1}/{total_parts}] Syncing: {part_num} (Element: {element_num or 'Unknown'})...", end="\r")
        
        # 2. Collect mappings
        results = []
        
        # If we already have an element_num, treat it as a definitive local mapping
        if element_num and str(element_num).strip():
            # Check if this mapping already exists and is correct in parts_all
            try:
                e_id_int = int(element_num)
                existing = query_db(
                    "SELECT part_num FROM public.parts_all WHERE element_id = %s",
                    (e_id_int,),
                    one=True
                )
                if existing and existing['part_num'] == part_num:
                    # Mapping is already correct, we can skip scraping for this part
                    # unless we want to find OTHER elements for it too.
                    # For a "maintenance sync", we usually want to skip if it's already known.
                    stats["existed"] += 1
                    continue
            except ValueError:
                pass
            
            results.append({
                "element_id": element_num,
                "design_id": design_num,
                "part_num": part_num,
                "source": "Local Inventory"
            })
        
        # Run recovery process for more associations or if missing
        # We use a slight delay to be respectful to Lego.com
        time.sleep(0.3)
        scraping_results = recover_part_ids(part_num, search_type='part')
        results.extend(scraping_results)
        
        if not results:
            continue
            
        # Deduplicate results for this part
        local_results = []
        seen_eid = set()
        for res in results:
            eid = str(res['element_id'])
            pnum = str(res['part_num'])
            if (eid, pnum) not in seen_eid:
                local_results.append(res)
                seen_eid.add((eid, pnum))

        for res in local_results:
            p_num = res['part_num']
            d_id = res['design_id']
            e_id = res['element_id']
            
            if not p_num or not e_id:
                continue
                
            # Cast for consistency
            try:
                e_id_int = int(e_id)
                d_id_int = int(d_id) if (d_id and str(d_id).lower() != 'null') else None
            except ValueError:
                continue

            # Check if this Element ID already exists in public.parts_all
            # If it does but with a DIFFERENT part_num, we will update it to match our current sync
            existing = query_db(
                "SELECT part_num FROM public.parts_all WHERE element_id = %s LIMIT 1",
                (e_id_int,),
                one=True
            )
            
            if existing:
                if existing['part_num'] == p_num:
                    stats["existed"] += 1
                else:
                    # Update all instances of this element_id to the new/current part_num 
                    # as per user's requirement to sync global references.
                    success = execute_db(
                        "UPDATE public.parts_all SET part_num = %s, design_id = %s WHERE element_id = %s",
                        (p_num, d_id_int, e_id_int)
                    )
                    if success:
                        stats["updated"] += 1
                    else:
                        stats["failed"] += 1
            else:
                success = execute_db(
                    "INSERT INTO public.parts_all (part_num, design_id, element_id) VALUES (%s, %s, %s)",
                    (p_num, d_id_int, e_id_int)
                )
                if success:
                    stats["added"] += 1
                else:
                    stats["failed"] += 1

    print("\n\n--- MAINTENANCE COMPLETE ---")
    print(f"Total Records Processed: {stats['processed']}")
    print(f"New Mappings Added:      {stats['added']}")
    print(f"Mappings Updated:        {stats['updated']}")
    print(f"Already Correct:         {stats['existed']}")
    print(f"Failures:               {stats['failed']}")

    print("\n\n--- MAINTENANCE COMPLETE ---")
    print(f"Total Parts Processed:   {stats['processed']}")
    print(f"New Mappings Added:      {stats['added']}")
    print(f"Already in Table:        {stats['existed']}")
    print(f"Failures:               {stats['failed']}")

if __name__ == "__main__":
    run_maintenance()

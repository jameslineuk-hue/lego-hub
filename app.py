from flask import Flask, render_template, request, jsonify, send_file
from flask_cors import CORS
import requests
import feedparser
import json
import os
from db_utils import query_db, execute_db, load_config
from brickset_service import BricksetService
from io import BytesIO
import reportlab
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
import datetime
import sys
import re
try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

app = Flask(__name__)
CORS(app)

# Load config
config = load_config()

# Get credentials from environment (priority) or config file
brickset_api_key = os.environ.get("BRICKSET_API_KEY") or config.get("brickset_api_key", "")
brickset_username = os.environ.get("BRICKSET_USERNAME") or config.get("brickset_username", "")
brickset_password = os.environ.get("BRICKSET_PASSWORD") or config.get("brickset_password", "")
brickset_user_token = os.environ.get("BRICKSET_USER_TOKEN") or config.get("brickset_user_token", "")

brickset_service = BricksetService(
    brickset_api_key,
    user_hash=brickset_user_token
)

# Login to Brickset to ensure userHash is valid if not already set or as a refresh
if not brickset_service.user_hash:
    if brickset_username and brickset_password:
        brickset_service.login(brickset_username, brickset_password)

# --- Routes ---

@app.route('/')
def dashboard():
    # Get some counts for the dashboard
    parts_count = query_db("SELECT COUNT(*) FROM lego_parts", one=True)['count']
    categories_count = query_db("SELECT COUNT(*) FROM dev.category", one=True)['count']
    all_parts_count = query_db("SELECT COUNT(*) FROM public.parts_all", one=True)['count']
    
    # Get owned sets count from Brickset
    sets_count = 0
    try:
        res = brickset_service.get_sets({"owned": 1, "pageSize": 1})
        sets_count = res.get("matches", 0)
    except Exception as e:
        print(f"Error fetching sets count: {e}")
        
    # Get database info
    db_type = config.get('database', {}).get('type', 'Unknown')
    db_name = config.get('database', {}).get('dbname', 'Unknown')
    db_version_rec = query_db("SELECT version FROM dev.dbversion LIMIT 1", one=True)
    db_version = db_version_rec['version'] if db_version_rec else 'Unknown'

    return render_template('dashboard.html', 
                          parts_count=parts_count, 
                          categories_count=categories_count,
                          all_parts_count=all_parts_count,
                          sets_count=sets_count,
                          db_type=db_type,
                          db_name=db_name,
                          db_version=db_version)

@app.route('/search')
def search_page():
    return render_template('parts_search.html')

@app.route('/contacts')
@app.route('/parts')
def parts_list():
    return render_template('parts_list.html')

@app.route('/information')
def information_page():
    return render_template('information.html')

@app.route('/sets')
def sets_page():
    return render_template('sets.html')

@app.route('/bargains')
def bargains_page():
    return render_template('bargains.html')

@app.route('/id-recovery')
def id_recovery_page():
    return render_template('id_recovery.html')

# --- Information API ---

@app.route('/api/info/categories')
def api_info_categories():
    # Get categories with part counts
    sql = """
        SELECT c.id, c.name, COUNT(lp.id) as part_count
        FROM dev.category c
        LEFT JOIN lego_parts lp ON c.id = lp.category_id
        GROUP BY c.id, c.name
        ORDER BY c.name
    """
    data = query_db(sql)
    return jsonify(data)

@app.route('/api/info/subgroups/<int:category_id>')
def api_info_subgroups(category_id):
    # Get category name
    cat = query_db("SELECT name FROM dev.category WHERE id = %s", (category_id,), one=True)
    if not cat: return jsonify({"error": "Category not found"}), 404
    
    # Get subgroups with part counts for this category
    sql = """
        SELECT s.id, s.name, COUNT(lp.id) as part_count
        FROM dev.subgroup s
        LEFT JOIN lego_parts lp ON s.id = lp.subgroup_id
        WHERE s.category_id = %s
        GROUP BY s.id, s.name
        ORDER BY s.name
    """
    data = query_db(sql, (category_id,))
    return jsonify({"category_name": cat['name'], "subgroups": data})

@app.route('/api/info/classes/<int:subgroup_id>')
def api_info_classes(subgroup_id):
    # Get subgroup details
    sub = query_db("""
        SELECT s.name, s.category_id, c.name as category_name 
        FROM dev.subgroup s 
        JOIN dev.category c ON s.category_id = c.id 
        WHERE s.id = %s
    """, (subgroup_id,), one=True)
    if not sub: return jsonify({"error": "Subgroup not found"}), 404
    
    # Get classes with part counts
    sql = """
        SELECT cl.id, cl.name, COUNT(lp.id) as part_count
        FROM dev.class cl
        LEFT JOIN lego_parts lp ON cl.id = lp.class_id
        WHERE cl.subgroupid = %s
        GROUP BY cl.id, cl.name
        ORDER BY cl.name
    """
    data = query_db(sql, (subgroup_id,))
    return jsonify({
        "subgroup_name": sub['name'], 
        "category_id": sub['category_id'],
        "category_name": sub['category_name'],
        "classes": data
    })

# --- API Endpoints ---

def resolve_element_to_design(element_id):
    """Attempt to find a part_num (design_id) for a given element_id."""
    # 1. Try local DBs
    # Try rebrick reference first
    raw_element = query_db("SELECT part_num FROM rebrick.elements WHERE element_id = %s", (element_id,), one=True)
    if raw_element:
        return raw_element.get('part_num')

    # Try user's inventory next
    raw_inventory = query_db("SELECT part_num FROM lego_parts WHERE element_num = %s", (str(element_id),), one=True)
    if raw_inventory:
        return raw_inventory.get('part_num')

    # 2. Try scraping Lego.com if not found locally
    if not BeautifulSoup:
        return None

    url = f"https://www.lego.com/en-gb/pick-and-build/pick-a-brick?query={element_id}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    }

    try:
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            soup = BeautifulSoup(resp.text, 'html.parser')
            for img in soup.find_all('img', alt=re.compile(f'Element {element_id}')):
                # Walk up ancestors to find Design ID
                p = img.parent
                for _ in range(10):
                    if p is None: break
                    text_content = p.get_text(separator=' ')
                    design_match = re.search(r'ID:\s*(\d+)', text_content)
                    if design_match:
                        return design_match.group(1)
                    p = p.parent
    except Exception as e:
        print(f"Error during element recovery scrape: {e}")

    return None

@app.route('/api/parts/search/<q>')
def api_search_part(q):
    search_type = request.args.get('type', 'part_num')
    part_num = q
    element_id = None

    # Handle Element ID search
    if search_type == 'element_id':
        element_id = q
        part_num = resolve_element_to_design(element_id)
        if not part_num:
            return jsonify({"found": False, "message": f"Element ID {element_id} could not be resolved to a part number."})

    # 1. Search local DB
    part = query_db("SELECT lp.*, c.name as category_name, cl.name as class_name, s.name as subgroup_name "
                    "FROM lego_parts lp "
                    "LEFT JOIN dev.category c ON lp.category_id = c.id "
                    "LEFT JOIN dev.class cl ON lp.class_id = cl.id "
                    "LEFT JOIN dev.subgroup s ON lp.subgroup_id = s.id "
                    "WHERE lp.part_num = %s", (part_num,), one=True)
    
    if part:
        # If we searched by element_id, make sure it's in the returned data
        if element_id:
            part['element_num'] = element_id
        return jsonify({"found": True, "source": "db", "data": part})
    
    # 2. If not found, try Brick Architect direct image
    ba_img_url = f"https://brickarchitect.com/content/parts-large/{part_num}.png"
    try:
        response = requests.head(ba_img_url, timeout=5)
        if response.status_code == 200:
            data = {
                "part_num": part_num,
                "image_url": ba_img_url,
                "label_url": f"https://brickarchitect.com/label/{part_num}-qr.lbx"
            }
            if element_id:
                data['element_num'] = element_id
            return jsonify({
                "found": True, 
                "source": "brick_architect", 
                "data": data
            })
    except Exception as e:
        print(f"Error checking BA Image: {e}")
    
    # 3. If image not found, try Brick Architect part page as fallback
    ba_page_url = f"https://brickarchitect.com/parts/{part_num}"
    try:
        # Use head first to check existence efficiently
        response = requests.head(ba_page_url, timeout=5, allow_redirects=True)
        if response.status_code == 200:
            data = {
                "part_num": part_num,
                "image_url": f"https://placehold.co/600x600?text=Part+{part_num}+Found+on+BA",
                "label_url": "https://placehold.co/200x200?text=Label+Unavailable"
            }
            if element_id:
                data['element_num'] = element_id
            return jsonify({
                "found": True, 
                "source": "brick_architect_page", 
                "data": data
            })
    except Exception as e:
        print(f"Error checking BA Page: {e}")
        
    return jsonify({"found": False})

@app.route('/api/parts/all-instances/<part_num>')
def api_get_all_instances(part_num):
    sql = """
        SELECT pa.element_id, pa.design_id, pa.part_num, e.color_id 
        FROM public.parts_all pa 
        LEFT JOIN rebrick.elements e ON pa.element_id = e.element_id 
        WHERE pa.part_num = %s 
        ORDER BY pa.element_id
    """
    instances = query_db(sql, (part_num,))
    return jsonify(instances)

@app.route('/api/parts', methods=['POST'])
def api_save_part():
    data = request.json
    # Check if category/class/subgroup exist, create if not (simplified)
    # In a real app, these would be pre-populated or managed separately.
    
    def get_or_create_lookup(table, name_or_id, parent_col=None, parent_id=None):
        if not name_or_id: return None
        # Check if it's an ID (from dropdown) or name (from new entry)
        try:
            val = int(name_or_id)
            return val
        except (ValueError, TypeError):
            # It's a name, search or create
            existing = query_db(f"SELECT id FROM {table} WHERE name = %s", (name_or_id,), one=True)
            if existing:
                return existing['id']
            else:
                if parent_col and parent_id is not None:
                    execute_db(f"INSERT INTO {table} (name, {parent_col}) VALUES (%s, %s)", (name_or_id, parent_id))
                else:
                    execute_db(f"INSERT INTO {table} (name) VALUES (%s)", (name_or_id,))
                
                new = query_db(f"SELECT id FROM {table} WHERE name = %s", (name_or_id,), one=True)
                if new:
                    return new['id']
                return None

    cat_id = get_or_create_lookup('dev.category', data.get('category'))
    sub_id = get_or_create_lookup('dev.subgroup', data.get('subgroup'), 'category_id', cat_id)
    cls_id = get_or_create_lookup('dev.class', data.get('class'), 'subgroupid', sub_id)
    
    # Insert or update
    success = execute_db(
        "INSERT INTO lego_parts (part_num, image_url, description, category_id, class_id, subgroup_id, design_num, element_num, label_url) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (part_num) DO UPDATE SET "
        "image_url = EXCLUDED.image_url, description = EXCLUDED.description, category_id = EXCLUDED.category_id, "
        "class_id = EXCLUDED.class_id, subgroup_id = EXCLUDED.subgroup_id, design_num = EXCLUDED.design_num, "
        "element_num = EXCLUDED.element_num, label_url = EXCLUDED.label_url",
        (data.get('part_num'), data.get('image_url'), data.get('description'), cat_id, cls_id, sub_id, data.get('design_num'), data.get('element_num'), data.get('label_url'))
    )
    
    if success:
        return jsonify({"status": "success"})
    return jsonify({"status": "error"}), 500

@app.route('/api/download', methods=['POST'])
def api_download():
    data = request.json
    url = data.get('url')
    type = data.get('type') # 'image' or 'label'
    part_num = data.get('part_num')
    
    if not url or not type or not part_num:
        return jsonify({"status": "error", "message": "Missing parameters"}), 400
        
    path_key = "images_path" if type == "image" else "labels_path"
    env_key = "IMAGES_PATH" if type == "image" else "LABELS_PATH"
    default_path = "downloads/images" if type == "image" else "downloads/labels"
    
    folder = os.environ.get(env_key) or config.get(path_key) or default_path
    
    if not folder:
        return jsonify({"status": "error", "message": f"Path for {type} not configured"}), 500
        
    try:
        # Create folder if it doesn't exist
        os.makedirs(folder, exist_ok=True)
        
        # Determine filename
        if type == "label":
            ext = "lbx"
        else:
            ext = url.split('.')[-1].split('?')[0] # Simple extension extraction
            if len(ext) > 4: ext = "png" # Fallback
            
        filename = f"{part_num}.{ext}" if type == "image" else f"{part_num}_label.{ext}"
        filepath = os.path.join(folder, filename)
        
        # Download
        response = requests.get(url)
        if response.status_code == 200:
            with open(filepath, 'wb') as f:
                f.write(response.content)
            return jsonify({"status": "success", "path": filepath})
        else:
            return jsonify({"status": "error", "message": f"Failed to download. Status: {response.status_code}"}), 500
            
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/parts', methods=['GET'])
def api_get_parts():
    parts = query_db("SELECT lp.*, c.name as category_name, cl.name as class_name, s.name as subgroup_name "
                     "FROM lego_parts lp "
                     "LEFT JOIN dev.category c ON lp.category_id = c.id "
                     "LEFT JOIN dev.class cl ON lp.class_id = cl.id "
                     "LEFT JOIN dev.subgroup s ON lp.subgroup_id = s.id "
                     "ORDER BY lp.created_at DESC")
    return jsonify(parts)

@app.route('/api/parts/<part_num>', methods=['DELETE'])
def api_delete_part(part_num):
    success = execute_db("DELETE FROM lego_parts WHERE part_num = %s", (part_num,))
    if success:
        return jsonify({"status": "success"})
    return jsonify({"status": "error"}), 500

@app.route('/api/lookups')
def api_lookups():
    # Only return top-level categories by default
    categories = query_db("SELECT id, name FROM dev.category ORDER BY name")
    return jsonify({
        "categories": categories
    })

@app.route('/api/lookups/subgroups/<int:category_id>')
def api_lookups_subgroups(category_id):
    subgroups = query_db("SELECT id, name FROM dev.subgroup WHERE category_id = %s ORDER BY name", (category_id,))
    return jsonify(subgroups)

@app.route('/api/lookups/classes/<int:subgroup_id>')
def api_lookups_classes(subgroup_id):
    classes = query_db("SELECT id, name FROM dev.class WHERE subgroupid = %s ORDER BY name", (subgroup_id,))
    return jsonify(classes)

# --- ID Recovery API ---

@app.route('/api/parts/recover-ids/<q>')
def api_recover_ids(q):
    search_type = request.args.get('type', 'id')
    
    if not BeautifulSoup:
        return jsonify({"error": "BeautifulSoup4 not installed. Please install it using 'pip install beautifulsoup4'"}), 500

    url = f"https://www.lego.com/en-gb/pick-and-build/pick-a-brick?query={q}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    }

    try:
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code != 200:
            return jsonify({"error": f"Lego.com returned status {resp.status_code}"}), 500

        soup = BeautifulSoup(resp.text, 'html.parser')
        results = []
        
        # 1. Search local DB first
        # Based on search type, we search differently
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
        # Strategy: Find images with "Element" in alt text and look for ID nearby
        for img in soup.find_all('img', alt=re.compile(r'Element \d+')):
            alt_text = img.get('alt', '')
            element_match = re.search(r'Element (\d+)', alt_text)
            if element_match:
                element_id = element_match.group(1)
                
                # Now look for the Design ID nearby.
                # Walk up ancestors until we find "ID: " text
                design_id = None
                p = img.parent
                for _ in range(10): # Walk up up to 10 levels
                    if p is None: break
                    text_content = p.get_text(separator=' ')
                    design_match = re.search(r'ID:\s*(\d+)', text_content)
                    if design_match:
                        design_id = design_match.group(1)
                        break
                    p = p.parent
                
                if element_id:
                    # Collect all potential part numbers for this element
                    p_nums = []
                    
                    # 1. The one we just searched for (if searching by part)
                    if search_type == 'part':
                        p_nums.append(str(q))
                    
                    # 2. Rebrick canonical
                    db_enr = query_db("SELECT part_num FROM rebrick.elements WHERE element_id = %s LIMIT 1", (element_id,), one=True)
                    if db_enr:
                        reb_num = db_enr.get('part_num')
                        if reb_num not in p_nums:
                            p_nums.append(reb_num)
                            
                    # If we still have no part_num, use the query anyway
                    if not p_nums:
                        p_nums.append(str(q))

                    for p_num in p_nums:
                        results.append({
                            "element_id": element_id,
                            "design_id": design_id,
                            "part_num": p_num,
                            "source": "Lego Pick a Brick"
                        })

        # Deduplicate
        unique_results = []
        seen = set()
        for r in results:
            # Normalize to strings for key
            eid = str(r['element_id'])
            did = str(r['design_id']) if r['design_id'] else ''
            key = (eid, did)
            if key not in seen:
                unique_results.append(r)
                seen.add(key)

        return jsonify({
            "query": q,
            "results": unique_results,
            "found": len(unique_results) > 0
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/parts/save-mapping', methods=['POST'])
def api_save_mapping():
    data = request.json
    part_num = data.get('part_num')
    design_id_raw = data.get('design_id')
    element_id_raw = data.get('element_id')

    if not part_num or not element_id_raw:
        return jsonify({"status": "error", "message": "Missing part_num or element_id"}), 400

    try:
        element_id = int(element_id_raw)
        design_id = int(design_id_raw) if (design_id_raw and str(design_id_raw).lower() != 'null') else None
    except ValueError:
        return jsonify({"status": "error", "message": "IDs must be numeric"}), 400

    # Check for existing
    existing = query_db(
        "SELECT 1 FROM public.parts_all WHERE part_num = %s AND (design_id = %s OR (design_id IS NULL AND %s IS NULL)) AND element_id = %s",
        (part_num, design_id, design_id, element_id),
        one=True
    )

    if existing:
        return jsonify({"status": "exists", "message": "Mapping already exists in public.parts_all"})

    success = execute_db(
        "INSERT INTO public.parts_all (part_num, design_id, element_id) VALUES (%s, %s, %s)",
        (part_num, design_id, element_id)
    )

    if success:
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Database operation failed"}), 500

# --- Brickset API ---

@app.route('/api/sets/themes')
def api_sets_themes():
    return jsonify(brickset_service.get_themes())

@app.route('/api/sets/search')
def api_sets_search():
    search_params = {
        "theme": request.args.get('theme', ''),
        "query": request.args.get('query', ''),
        "owned": request.args.get('owned', ''),  # 1 or 0
        "pageSize": 200,
        "pageNumber": request.args.get('page', 1)
    }
    # Clean up empty params
    search_params = {k: v for k, v in search_params.items() if v}
    res = brickset_service.get_sets(search_params)
    return jsonify(res.get("sets", []))

@app.route('/api/sets/collection', methods=['POST'])
def api_sets_collection():
    data = request.json
    result = brickset_service.set_collection(
        set_id=data.get('setID'),
        owned=data.get('owned', True),
        qty_owned=data.get('qtyOwn', 1)
    )
    return jsonify(result)

# --- Bargains ---

@app.route('/api/bargains')
def api_bargains():
    import re
    feed_url = "https://brickset.com/feed/amazon/uk"
    feed = feedparser.parse(feed_url)
    bargains = []
    
    for entry in feed.entries:
        # The feed handles multiple discounts in one digest
        summary_html = entry.summary
        
        # More robust regex to catch set number and name
        matches = re.finditer(r'<a class="amazonlink"[^>]*>(\d+)</a>.*?<a[^>]*>([^<]+)</a>', summary_html, re.DOTALL)
        
        found_any = False
        for match in matches:
            found_any = True
            set_num = match.group(1)
            name = match.group(2).strip()
            
            row_snippet = summary_html[match.end():match.end()+100]
            price_match = re.search(r'<td>([^<]+)', row_snippet)
            discount_info = price_match.group(1).strip() if price_match else ""
            
            bargains.append({
                "title": f"{set_num} {name}",
                "link": entry.link,
                "summary": f"Discounted to {discount_info}" if discount_info else "Check link for details",
                "published": entry.published,
                "image": f"https://images.brickset.com/sets/images/{set_num}-1.jpg"
            })
            
        if not found_any:
            # Single set fallback
            set_num_match = re.search(r'^(\d+)', entry.title)
            set_num = set_num_match.group(1) if set_num_match else None
            
            image_url = f"https://images.brickset.com/sets/images/{set_num}-1.jpg" if set_num else "https://images.brickset.com/sets/images/0-1.jpg"
            
            bargains.append({
                "title": entry.title,
                "link": entry.link,
                "summary": re.sub('<[^<]+?>', '', entry.summary)[:150].strip(),
                "published": entry.published,
                "image": image_url
            })
            
    return jsonify(bargains)

# --- Export ---

@app.route('/api/export/pdf', methods=['GET', 'POST'])
def export_pdf():
    query = """
        SELECT lp.*, c.name as category_name, cl.name as class_name 
        FROM lego_parts lp 
        LEFT JOIN dev.category c ON lp.category_id = c.id
        LEFT JOIN dev.class cl ON lp.class_id = cl.id
    """
    params = ()
    
    if request.method == 'POST' and request.is_json:
        part_nums = request.json.get('part_nums', [])
        if part_nums:
            placeholders = ','.join(['%s'] * len(part_nums))
            query += f" WHERE lp.part_num IN ({placeholders})"
            params = tuple(part_nums)
            
    query += " ORDER BY c.name, lp.part_num"
    parts = query_db(query, params)
    
    buffer = BytesIO()
    # Use landscape for a wider table format
    doc = SimpleDocTemplate(buffer, pagesize=landscape(letter), rightMargin=30, leftMargin=30, topMargin=30, bottomMargin=30)
    elements = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'TitleStyle',
        parent=styles['Heading1'],
        alignment=1, # Center
        spaceAfter=20,
        textColor=colors.HexColor('#006eb7') # Lego blue
    )
    
    desc_style = ParagraphStyle(
        'DescStyle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9,
        leading=11
    )
    
    elements.append(Paragraph("Lego Master Hub - Parts Catalog", title_style))
    
    # Table Header
    data = [["Part #", "Description", "Category", "Class", "Element #", "Design #"]]
    
    for part in parts:
        if not part: continue
        desc_text = part.get('description') or ''
        data.append([
            str(part.get('part_num', 'N/A')),
            Paragraph(desc_text, desc_style),
            str(part.get('category_name') or 'N/A'),
            str(part.get('class_name') or 'N/A'),
            str(part.get('element_num') or 'N/A'),
            str(part.get('design_num') or 'N/A')
        ])
        
    # Column widths adjusted for landscape (Total width approx 730 points)
    t = Table(data, colWidths=[60, 260, 110, 110, 95, 95])
    
    # Table styles
    table_style = TableStyle([
        # Header formatting
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#006eb7')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 12),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('TOPPADDING', (0, 0), (-1, 0), 12),
        
        # Body formatting
        ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 1), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 8),
        ('TOPPADDING', (0, 1), (-1, -1), 8),
        ('GRID', (0, 0), (-1, -1), 1, colors.HexColor('#dee2e6')),
    ])
    
    # Alternating row colors
    for i in range(1, len(data)):
        bg_color = colors.HexColor('#f8f9fa') if i % 2 == 0 else colors.white
        table_style.add('BACKGROUND', (0, i), (-1, i), bg_color)
        
    t.setStyle(table_style)
    elements.append(t)
    
    doc.build(elements)
    buffer.seek(0)
    return send_file(buffer, as_attachment=True, download_name='lego_parts_inventory.pdf', mimetype='application/pdf')

@app.route('/maintenance')
def maintenance_page():
    return render_template('maintenance.html')

@app.route('/api/maintenance/lookups/<table_name>', methods=['GET'])
def api_get_lookups(table_name):
    allowed = ['category', 'subgroup', 'class']
    if table_name not in allowed: return jsonify([]), 400
    
    table = f"dev.{table_name}"
    if table_name == 'subgroup':
        data = query_db(f"SELECT s.*, c.name as category_name FROM {table} s LEFT JOIN dev.category c ON s.category_id = c.id ORDER BY s.name")
    elif table_name == 'class':
        data = query_db(f"SELECT cl.*, s.name as subgroup_name FROM {table} cl LEFT JOIN dev.subgroup s ON cl.subgroupid = s.id ORDER BY cl.name")
    else:
        data = query_db(f"SELECT * FROM {table} ORDER BY name")
        
    return jsonify(data)

@app.route('/api/maintenance/lookups/<table_name>', methods=['POST'])
def api_save_lookup(table_name):
    allowed = ['category', 'subgroup', 'class']
    if table_name not in allowed: return jsonify({"status": "error", "message": "Invalid table"}), 400
    
    data = request.json
    table = f"dev.{table_name}"
    id = data.get('id')
    name = data.get('name')
    
    if id == "": id = None
    
    success = False
    if id: # Update
        if table_name == 'category':
            success = execute_db(f"UPDATE {table} SET name = %s WHERE id = %s", (name, id))
        elif table_name == 'subgroup':
            cat_id = data.get('category_id') or None
            success = execute_db(f"UPDATE {table} SET name = %s, category_id = %s WHERE id = %s", (name, cat_id, id))
        elif table_name == 'class':
            sub_id = data.get('subgroupid') or None
            success = execute_db(f"UPDATE {table} SET name = %s, subgroupid = %s WHERE id = %s", (name, sub_id, id))
    else: # Insert
        if table_name == 'category':
            success = execute_db(f"INSERT INTO {table} (name) VALUES (%s)", (name,))
        elif table_name == 'subgroup':
            cat_id = data.get('category_id') or None
            success = execute_db(f"INSERT INTO {table} (name, category_id) VALUES (%s, %s)", (name, cat_id))
        elif table_name == 'class':
            sub_id = data.get('subgroupid') or None
            success = execute_db(f"INSERT INTO {table} (name, subgroupid) VALUES (%s, %s)", (name, sub_id))
            
    if success:
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Database operation failed. Check logs."}), 500

@app.route('/api/maintenance/lookups/<table_name>/<int:id>', methods=['DELETE'])
def api_delete_lookup(table_name, id):
    allowed = ['category', 'subgroup', 'class']
    if table_name not in allowed:
        return jsonify({"status": "error", "message": "Invalid table"}), 400

    success = execute_db(f"DELETE FROM dev.{table_name} WHERE id = %s", (id,))
    if success:
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Cannot delete item. It may be in use by other parts or records."}), 400

@app.route('/api/maintenance/refresh', methods=['POST'])
def api_refresh_assets():
    req_type = request.json.get('type')
    parts = query_db("SELECT part_num, image_url, label_url FROM lego_parts")
    
    path_key = "images_path" if req_type == "image" else "labels_path"
    env_key = "IMAGES_PATH" if req_type == "image" else "LABELS_PATH"
    default_path = "downloads/images" if req_type == "image" else "downloads/labels"

    folder = os.environ.get(env_key) or config.get(path_key) or default_path
    
    if not folder:
        return jsonify({"status": "error", "message": "Path not configured"}), 500
        
    log_file = os.path.join(os.path.dirname(__file__), f'{req_type}_refresh_errors.log')
    results = {"total": len(parts), "downloaded": 0, "errors": 0, "already_exists": 0, "log_generated": False, "log_path": log_file}
    
    with open(log_file, 'w') as f:
        f.write(f"--- {req_type.upper()} REFRESH ERRORS: {datetime.datetime.now()} ---\n\n")

    for p in parts:
        url = p.get('image_url') if req_type == "image" else p.get('label_url')
        if not url: continue
        
        ext = "lbx" if req_type == "label" else url.split('.')[-1].split('?')[0]
        if len(ext) > 4 and req_type != "label": ext = "png"
        
        filename = f"{p['part_num']}.{ext}" if req_type == "image" else f"{p['part_num']}_label.{ext}"
        filepath = os.path.join(folder, filename)
        
        if os.path.exists(filepath):
            results["already_exists"] += 1
            continue
            
        try:
            res = requests.get(url, timeout=5)
            if res.status_code == 200:
                with open(filepath, 'wb') as f:
                    f.write(res.content)
                results["downloaded"] += 1
            else:
                results["errors"] += 1
                results["log_generated"] = True
                with open(log_file, 'a') as f:
                    f.write(f"Part {p['part_num']}: HTTP {res.status_code} - {url}\n")
        except Exception as e:
            results["errors"] += 1
            results["log_generated"] = True
            with open(log_file, 'a') as f:
                f.write(f"Part {p['part_num']}: ERROR {str(e)} - {url}\n")
            
    return jsonify(results)

@app.route('/api/maintenance/sync-elements', methods=['POST'])
def api_sync_elements():
    parts = query_db("SELECT part_num FROM lego_parts WHERE element_num IS NULL OR element_num = ''")
    
    updated_count = 0
    not_found_count = 0
    log_file = os.path.join(os.path.dirname(__file__), 'sync_unmatched.log')
    
    if not parts:
        return jsonify({"status": "success", "message": "No parts missing Element IDs found.", "total_attempted": 0, "updated": 0, "not_found": 0})

    try:
        with open(log_file, 'w') as f:
            f.write(f"--- FAILED ELEMENT SYNC: {datetime.datetime.now()} ---\n")
            f.write(f"The following Part Numbers were found but have NO matching Element ID in rebrick.elements:\n\n")

        for p in parts:
            part_num = p['part_num']
            try:
                # 1. Try Rebrick reference first
                element = query_db("SELECT element_id FROM rebrick.elements WHERE part_num = %s LIMIT 1", (part_num,), one=True)
                
                # 2. Try Global Mappings (parts_all) if not in Rebrick
                if not element:
                    element = query_db("SELECT element_id FROM public.parts_all WHERE part_num = %s LIMIT 1", (part_num,), one=True)

                if element:
                    success = execute_db("UPDATE lego_parts SET element_num = %s WHERE part_num = %s", (element['element_id'], part_num))
                    if success:
                        updated_count += 1
                    else:
                        raise Exception(f"Database update failed for part {part_num}")
                else:
                    with open(log_file, 'a') as f:
                        f.write(f"{part_num}\n")
                    not_found_count += 1
            except Exception as inner_e:
                print(f"Error syncing part {part_num}: {inner_e}", file=sys.stderr)
                not_found_count += 1

        return jsonify({
            "status": "success",
            "total_attempted": len(parts),
            "updated": updated_count,
            "not_found": not_found_count,
            "log_generated": not_found_count > 0,
            "log_path": log_file
        })
    except Exception as e:
        print(f"Sync operation error: {e}", file=sys.stderr)
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/maintenance/sync-parts-all', methods=['POST'])
def api_sync_parts_all():
    import subprocess
    try:
        python_bin = sys.executable
        script_path = os.path.join(os.path.dirname(__file__), 'maintenance_sync_parts.py')
        subprocess.Popen([python_bin, script_path])
        return jsonify({"status": "success", "message": "Global parts synchronization started in background. Check server logs for progress."})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

if __name__ == '__main__':
    # HF Spaces requires host 0.0.0.0 and port 7860
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', 7680))
    debug = os.environ.get('DEBUG', 'False').lower() == 'true'
    app.run(debug=debug, host=host, port=port)

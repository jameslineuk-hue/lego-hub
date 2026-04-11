import requests
import json

class BricksetService:
    def __init__(self, api_key, user_hash=None):
        self.api_key = api_key
        self.base_url = "https://brickset.com/api/v3.asmx"
        self.user_hash = user_hash

    def login(self, username, password):
        url = f"{self.base_url}/login"
        payload = {
            "apiKey": self.api_key,
            "username": username,
            "password": password
        }
        response = requests.post(url, data=payload)
        data = response.json()
        if data.get("status") == "success":
            self.user_hash = data.get("hash")
            return self.user_hash
        return None

    def check_key(self):
        url = f"{self.base_url}/checkKey"
        params = {"apiKey": self.api_key}
        response = requests.get(url, params=params)
        return response.json()

    def get_themes(self):
        url = f"{self.base_url}/getThemes"
        params = {"apiKey": self.api_key}
        response = requests.get(url, params=params)
        return response.json().get("themes", [])

    def get_sets(self, params):
        url = f"{self.base_url}/getSets"
        # Default params
        query_params = {
            "apiKey": self.api_key,
            "userHash": self.user_hash or ""
        }
        query_params.update(params)
        
        # Brickset API v3 expects a JSON string for the 'params' argument in some cases, 
        # but the underlying getSets call usually takes a structured 'params' object.
        # According to documentation, it's often passed as a single 'params' string containing JSON.
        
        full_params = {
            "apiKey": self.api_key,
            "userHash": self.user_hash or "",
            "params": json.dumps(params)
        }
        
        response = requests.get(url, params=full_params)
        json_res = response.json()
        return {
            "sets": json_res.get("sets", []),
            "matches": json_res.get("matches", 0)
        }

    def set_collection(self, set_id, owned=True, qty_owned=1):
        if not self.user_hash:
            return {"status": "error", "message": "Not logged in"}
            
        url = f"{self.base_url}/setCollection"
        
        # Collection details must be inside a JSON string for the 'params' argument
        collection_params = {
            "own": 1 if owned else 0,
            "qtyOwned": qty_owned if owned else 0
        }
        
        payload = {
            "apiKey": self.api_key,
            "userHash": self.user_hash,
            "setID": set_id,
            "params": json.dumps(collection_params)
        }
        
        response = requests.post(url, data=payload)
        return response.json()

    def get_user_hash(self):
        return self.user_hash

import os, json
from google import genai
from dotenv import load_dotenv

load_dotenv()
client = genai.Client(api_key=os.environ.get('GEMINI_API_KEY'))
file_content = """# Mobile Controller
Hello world.
"""
prompt = "add the test comment at top of the file"
response = client.models.generate_content(
    model="gemini-2.5-flash",
    contents=f"Here is a file:\n\n{file_content}\n\nRequest: {prompt}\n\nReturn JSON with 'explanation' (string) and 'new_content' (string, the complete updated file) keys.",
    config={"response_mime_type": "application/json"}
)
print("RESPONSE TEXT:")
print(response.text)
try:
    data = json.loads(response.text)
    print("\nPARSED KEYS:", data.keys())
    print("\nNEW CONTENT:\n", data.get("new_content"))
except Exception as e:
    print("Error parsing JSON:", e)

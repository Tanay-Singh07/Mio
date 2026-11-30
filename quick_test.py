"""Quick test without audio components."""

print("=" * 50)
print("       MIO ASSISTANT - QUICK TEST")
print("=" * 50)

# Test 1: Imports
print("\n1. Testing imports...")
try:
    import speech_recognition as sr
    print("   ✓ speech_recognition")
except ImportError as e:
    print(f"   ✗ speech_recognition: {e}")

try:
    import pyttsx3
    print("   ✓ pyttsx3")
except ImportError as e:
    print(f"   ✗ pyttsx3: {e}")

try:
    import webbrowser
    print("   ✓ webbrowser")
except ImportError as e:
    print(f"   ✗ webbrowser: {e}")

try:
    import requests
    print("   ✓ requests")
except ImportError as e:
    print(f"   ✗ requests: {e}")

try:
    from config import MODEL_FAST
    from groq import Groq
    print("   ✓ groq")
except ImportError as e:
    print(f"   ✗ groq: {e}")

# Test 2: Microphone detection
print("\n2. Testing microphone detection...")
try:
    import speech_recognition as sr
    mic_list = sr.Microphone.list_microphone_names()
    if mic_list:
        print(f"   ✓ Found {len(mic_list)} microphone(s)")
        for i, mic in enumerate(mic_list[:3]):
            print(f"     - {mic}")
    else:
        print("   ✗ No microphones found")
except Exception as e:
    print(f"   ✗ Microphone error: {e}")

# Test 3: Groq API
print("\n3. Testing Groq API...")
try:
    from groq import Groq
    from secure_config import SecureConfig
    GROQ_API_KEY = SecureConfig().get_secret("groq_api_key")
    if not GROQ_API_KEY:
        raise RuntimeError("No Groq API key found. Run: python secure_config.py --setup")
    client = Groq(api_key=GROQ_API_KEY)
    completion = client.chat.completions.create(
        messages=[{"role": "user", "content": "Say hello in 3 words"}],
        model=MODEL_FAST,
    )
    response = completion.choices[0].message.content
    print(f"   ✓ Groq API working!")
    print(f"   Response: {response}")
except Exception as e:
    print(f"   ✗ Groq API error: {e}")

# Test 4: TTS Engine init (no audio)
print("\n4. Testing TTS engine init...")
try:
    import pyttsx3
    engine = pyttsx3.init()
    engine.setProperty('rate', 170)
    print("   ✓ TTS engine initialized")
except Exception as e:
    print(f"   ✗ TTS error: {e}")

print("\n" + "=" * 50)
print("Tests complete! If all passed, run: python main.py")
print("=" * 50)

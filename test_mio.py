"""
Test script to verify all Mio dependencies are working correctly.
Run this before running the main assistant.
"""
import asyncio
import os
import pytest

def test_imports():
    """Test all required imports."""
    print("Testing imports...")
    
    try:
        import speech_recognition as sr
        print("✓ speech_recognition imported")
    except ImportError as e:
        print(f"✗ speech_recognition failed: {e}")
        return False
    
    try:
        import edge_tts
        print("✓ edge_tts imported")
    except ImportError as e:
        print(f"✗ edge_tts failed: {e}")
        return False
    
    try:
        import webbrowser
        print("✓ webbrowser imported")
    except ImportError as e:
        print(f"✗ webbrowser failed: {e}")
        return False
    
    try:
        import requests
        print("✓ requests imported")
    except ImportError as e:
        print(f"✗ requests failed: {e}")
        return False
    
    try:
        from groq import Groq
        print("✓ groq imported")
    except ImportError as e:
        print(f"✗ groq failed: {e}")
        return False
    
    return True

def test_speech_recognition():
    """Test microphone access."""
    print("\nTesting microphone...")
    import speech_recognition as sr
    
    try:
        recognizer = sr.Recognizer()
        with sr.Microphone() as source:
            print("✓ Microphone accessible")
        return True
    except Exception as e:
        print(f"✗ Microphone error: {e}")
        return False

@pytest.mark.asyncio
async def test_edge_tts_async():
    """Test Edge-TTS voice synthesis."""
    import edge_tts
    import os
    import pygame
    import time
    
    try:
        communicate = edge_tts.Communicate("Test", "en-US-AnaNeural")
        await communicate.save("test_voice.mp3")
        
        if os.path.exists("test_voice.mp3"):
            print("✓ Edge-TTS voice generated")
            # Play the test audio using pygame (Windows compatible)
            try:
                pygame.mixer.init()
                pygame.mixer.music.load("test_voice.mp3")
                pygame.mixer.music.play()
                while pygame.mixer.music.get_busy():
                    time.sleep(0.1)
                pygame.mixer.music.unload()
                print("✓ Audio playback working")
            except Exception as e:
                print(f"✗ Audio playback error: {e}")
            finally:
                pygame.mixer.quit()
            os.remove("test_voice.mp3")
            return True
        else:
            print("✗ Failed to generate voice file")
            return False
    except Exception as e:
        print(f"✗ Edge-TTS error: {e}")
        return False

def test_edge_tts():
    """Test text-to-speech engine."""
    print("\nTesting Edge-TTS (Anime Voice)...")
    return asyncio.run(test_edge_tts_async())

def test_groq_connection():
    """Test Groq API connection."""
    print("\nTesting Groq API...")
    from groq import Groq
    from config import MODEL_FAST
    from secure_config import SecureConfig

    GROQ_API_KEY = SecureConfig().get_secret("groq_api_key")
    if not GROQ_API_KEY:
        print("  No Groq API key found. Run: python secure_config.py --setup")
        return False

    try:
        client = Groq(api_key=GROQ_API_KEY)
        completion = client.chat.completions.create(
            messages=[
                {"role": "user", "content": "Say 'Hello' in one word"}
            ],
            model=MODEL_FAST,
        )
        response = completion.choices[0].message.content
        print(f"✓ Groq API working - Response: {response[:50]}...")
        return True
    except Exception as e:
        print(f"✗ Groq API error: {e}")
        return False

if __name__ == "__main__":
    print("=" * 50)
    print("       MIO ASSISTANT - DEPENDENCY TEST")
    print("=" * 50)
    
    all_passed = True
    
    if not test_imports():
        all_passed = False
    
    if not test_speech_recognition():
        all_passed = False
    
    if not test_edge_tts():
        all_passed = False
    
    if not test_groq_connection():
        all_passed = False
    
    print("\n" + "=" * 50)
    if all_passed:
        print("✓ ALL TESTS PASSED! Mio is ready to run.")
        print("Run: python main.py")
    else:
        print("✗ Some tests failed. Please fix the issues above.")
    print("=" * 50)

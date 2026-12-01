import speech_recognition as sr

recognizer = sr.Recognizer()

with sr.Microphone() as source:
    print("NEON: Listening...")
    recognizer.adjust_for_ambient_noise(source, duration=1)
    audio = recognizer.listen(source)

print("NEON: Processing your voice...")

try:
    text = recognizer.recognize_google(audio)
    print("You said:", text)

except sr.UnknownValueError:
    print("NEON could not understand you.")

except sr.RequestError:
    print("Speech recognition service is unavailable.")
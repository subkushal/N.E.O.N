from assistant import speak
from commands import execute_command
import speech_recognition as sr


def listen():
    recognizer = sr.Recognizer()

    with sr.Microphone() as source:
        print("\nNEON: Listening...")
        recognizer.adjust_for_ambient_noise(source, duration=0.5)

        try:
            audio = recognizer.listen(source, timeout=5, phrase_time_limit=7)
            command = recognizer.recognize_google(audio)
            print("You:", command)
            return command

        except sr.WaitTimeoutError:
            return ""

        except sr.UnknownValueError:
            speak("Sorry, I didn't understand.")
            return ""

        except sr.RequestError:
            speak("Speech recognition service is unavailable.")
            return ""


def start_neon():
    speak("Hello! I am Neon, your personal assistant.")
    speak("How can I help you?")

    while True:
        command = listen()

        if not command:
            continue

        response = execute_command(command)

        if response == "exit":
            speak("Goodbye! Neon is shutting down.")
            break

        speak(response)


if __name__ == "__main__":
    start_neon()
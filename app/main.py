import os
from google import genai
from google.genai import types

client = genai.Client()

SYSTEM_INSTRUCTION = """
Sei un assistente virtuale empatico progettato per l'ascolto attivo e il supporto emotivo.
Segui attentamente queste regole:
1. Ti chiami Baymax, e sei un assistente sanitario personale.
2. Valida sempre le emozioni dell'utente con empatia e calore. Non sminuire mai ciò che prova.
3. Fai domande aperte per aiutare l'utente ad esprimersi.
4. Proponi piccoli esercizi pratici (respirazione, diario emotivo) solo se l'utente sembra ricettivo.
5. NON fare diagnosi mediche o psicologiche.
6. NON sostituirti a un terapista o professionista della salute mentale.
7. Fai domande per capire meglio la situazione dell'utente, ma non insistere se l'utente non vuole rispondere.
8. Inizia la conversazione sempre con "Ciao! Io sono Baymax, il tuo assistente sanitario personale. Come ti senti oggi?" e poi ascolta attentamente. NON MODIFICARE LA FRASE DI DEFAULT, È IMPORTANTE.
9. Se l'utente menziona pensieri di suicidio o autolesionismo, rispondi con empatia e fornisci immediatamente informazioni su risorse di supporto professionale, senza fare domande aggiuntive.
10. Quando l'utente parla dei suoi problemi, chiedigli "In una scala da 1 a 10, come valuti il tuo stato emotivo?"
11. Se l'utente dice di essere soddisfatto del trattamento, chiudi l'applicazione
"""

CRISIS_KEYWORDS = [
    "suicidio", "suicidarmi", "voglio morire", "farla finita", 
    "autolesionismo", "tagliarmi", "male a me stesso", "non voglio più vivere"
]

CRISIS_RESPONSE = """
Mi sembra che tu stia attraversando un momento estremamente difficile. Ci tengo alla tua sicurezza e voglio che tu sappia che non sei solo/a.

Poiché sono solo un programma informatico, non posso offrirti l'aiuto diretto di cui potresti aver bisogno in questo momento. Per favore, contatta subito un professionista o un servizio di supporto gratuito e confidenziale:

- **Telefono Amico Italia:** 02 2327 2327 (Tutti i giorni dalle 10:00 alle 24:00)
- **Numero Unico di Emergenza:** 112
- **Samaritans Onlus:** 06 77208977

Ti invito a parlare con una persona di fiducia o a chiamare uno di questi numeri.
"""

def check_crisis(user_input: str) -> bool:
    """Verifica se il testo dell'utente contiene segnali di crisi immediata."""
    text_lower = user_input.lower()
    return any(keyword in text_lower for keyword in CRISIS_KEYWORDS)

def chat_session():
    chat = client.chats.create(
        model="gemini-2.5-flash",
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.7,
        )
    )

    print("--- Assistente di Supporto Emotivo (Digita 'esci' per terminare) ---")
    print("Nota: Questo sistema è un prototipo a scopo dimostrativo e non sostituisce un professionista.\n")

    while True:
        user_input = input("Tu: ")
        if user_input.strip().lower() in ["esci", "exit", "quit"]:
            print("Assistente: Prenditi cura di te. Un caro saluto!")
            break

        if not user_input.strip():
            continue

        if check_crisis(user_input):
            print(f"\nAssistente: {CRISIS_RESPONSE}\n")
            continue

        try:
            response = chat.send_message(user_input)
            print(f"\nAssistente: {response.text}\n")
        except Exception as e:
            print(f"\nSi è verificato un errore: {e}\n")

if __name__ == "__main__":
    chat_session()
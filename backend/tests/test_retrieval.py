"""Search over the seeded help articles (needs `make seed`)."""

from app.rag.search import hybrid_search

# expected article -> ways customers ask for it
QUESTIONS = {
    "Refund timelines": [
        "how long does a refund take", "when will my refund arrive",
        "I was charged twice for the same order",
    ],
    "Refund approval limits": [
        "can you automatically approve my refund",
        "is there a limit on refunds without human approval",
    ],
    "Order cancellation policy": [
        "can I cancel my order", "how long do I have to cancel an order",
        "can I cancel after it has shipped",
    ],
    "Return window": [
        "what is the return window", "can I return jeans I bought", "are all items returnable",
    ],
    "Delayed delivery": ["my order hasn't arrived yet", "my order is late, what should I do"],
    "Payment failure reasons": [
        "why did my payment fail", "why was my card declined",
        "do I need to pay again after a failed payment",
    ],
    "Warranty coverage": ["does warranty cover physical damage", "how long is the warranty"],
    "Changing a delivery address": [
        "can I change my delivery address after ordering",
        "can support update my shipping address",
    ],
}
OFF_TOPIC = [
    "what is the meaning of life", "recommend me a good movie", "how do I bake a chocolate cake",
    "tell me a joke", "what's the weather like today",
]


async def test_every_question_finds_its_article(session):
    missed = []
    for title, questions in QUESTIONS.items():
        for question in questions:
            found = [r.document_title for r in await hybrid_search(session, question)]
            if title not in found:
                missed.append((question, title, found))
    assert not missed


async def test_off_topic_questions_find_nothing(session):
    found = {q: await hybrid_search(session, q) for q in OFF_TOPIC}
    assert not {q: results for q, results in found.items() if results}

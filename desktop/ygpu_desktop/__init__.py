"""Application desktop Y-GPU : met le GPU d'un ordinateur interne de l'entreprise au service de Y-GPU.

Quand la file du serveur GPU (vast.ai) est trop longue, Y-GPU confie des validations et des conversations aux
ordinateurs internes en ligne. Cette application réserve ces tâches, les calcule avec le moteur local (llama.cpp
`llama-server`, rustingstrata, Ollama… : toute API compatible OpenAI) et renvoie la réponse à Y-GPU, qui la contrôle
avant de la transmettre à l'application concernée. Aucune dépendance hors bibliothèque standard de Python.
"""
__version__ = "1.0.0"

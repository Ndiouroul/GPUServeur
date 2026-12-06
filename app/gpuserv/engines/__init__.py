"""Moteurs d'exécution : RustingStrata (instances GGUF supervisées) et moteur local de repli (sans GPU)."""


class EngineUnavailable(Exception):
    """Instance injoignable, surchargée ou en échec : la requête peut être réessayée (jamais facturée)."""


class EngineError(Exception):
    """Réponse inexploitable du modèle (non facturée)."""

"""Service comptable indépendant de GPUServeur (§16.1, §19.13).

Il possède sa propre base (tables acc_*), consomme les événements métier, tient le grand livre chaîné
et expose une API interne. L'application principale n'écrit jamais dans ses tables.
"""

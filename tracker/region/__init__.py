"""Distressed commercial property outside New Jersey (CT, PA, NY State excluding NYC).

Each state module returns plain dicts in the map's property shape; store.py keeps them in
data/region.db, detects changes, and export writes data/map_<state>.json for the site.
"""

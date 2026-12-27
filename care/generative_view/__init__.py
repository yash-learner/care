"""
Generative view (proof of concept).

A clinician describes the screen they want. A model (or the built-in
simulator) answers with a "recipe": plain JSON that names blocks from a menu
the frontend sent. No patient data enters or leaves this package: the frontend
draws the recipe and reads the data through CARE's usual APIs.
"""

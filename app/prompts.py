"""Build the prompts that keep the presenter and performance consistent."""

CHROMA_GREEN = "#00FF00"
EXPRESSIVENESS = ("low", "medium", "high")


def build_presenter_prompt(description: str, outfit: str) -> str:
    person = " ".join(description.split())
    clothes = " ".join(outfit.split())
    if not person or not clothes:
        raise ValueError("A presenter description and outfit are both required.")
    return (
        "Photorealistic waist-up portrait of one original fictional adult, facing the camera, "
        "standing still with arms relaxed. Sharp eyes, natural skin texture, "
        "even studio lighting, no motion blur. "
        f"The person: {person}. "
        f"Outfit: {clothes}. "
        "The clothing must not be green and must contrast clearly with the backdrop. "
        f"Solid flat chroma-key green background, uniform {CHROMA_GREEN}, "
        "no folds, no shadows on the backdrop, no furniture, and no other objects."
    )


def build_motion_prompt(direction: str, expressiveness: str) -> str:
    if expressiveness not in EXPRESSIVENESS:
        raise ValueError("Expressiveness must be low, medium, or high.")
    movement = " ".join(direction.split()) or ("The person speaks directly to the camera.")
    return (
        f"The person from the reference image stands still in waist-up portrait framing against "
        f"a solid flat uniform {CHROMA_GREEN} chroma-key green background, speaking in exact sync "
        f"with the reference audio. {movement} Expressiveness: {expressiveness}. "
        "Stay standing in one place. Do not walk, turn away, or change face, clothing, "
        "hair, or identity. Use small natural head movement and accurate lip sync. "
        "Keep the camera completely locked and still, the original waist-up framing, "
        f"and the uniform flat {CHROMA_GREEN} chroma green backdrop with no shadows."
    )

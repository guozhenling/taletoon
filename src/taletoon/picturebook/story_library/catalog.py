from __future__ import annotations

from .schemas import LearningRecommendation, StoryBeat, StoryBlueprint, StoryCharacter


def _beat(
    beat_id: str, beat_type: str, purpose: str, action: str, change: str, *, resolves: str | None = None
) -> StoryBeat:
    return StoryBeat(
        beat_id=beat_id,
        beat_type=beat_type,
        purpose=purpose,
        action=action,
        expected_change=change,
        must_be_resolved_by=resolves,
    )


THREE_LITTLE_PIGS = StoryBlueprint(
    story_id="three_little_pigs",
    title_zh="三只小猪",
    title_en="The Three Little Pigs",
    source_family="格林童话改编",
    adaptation_policy="保留建屋、受阻、合作建成安全屋的因果链；冲突只表现为追逐和选择，不表现伤害。",
    characters=[
        StoryCharacter(character_id="pig_1", name="Pip", role="builder", traits="curious, likes straw"),
        StoryCharacter(character_id="pig_2", name="Pep", role="builder", traits="careful, likes sticks"),
        StoryCharacter(character_id="pig_3", name="Pippo", role="builder", traits="patient, likes bricks"),
        StoryCharacter(character_id="wolf", name="Wolf", role="visitor", traits="noisy but harmless"),
    ],
    required_beats=[
        _beat(
            "setup",
            "setup",
            "introduce the three siblings",
            "The three pigs leave home together.",
            "They choose to build homes.",
        ),
        _beat(
            "desire",
            "desire",
            "make the goal clear",
            "Each pig chooses a building material.",
            "Three different plans begin.",
        ),
        _beat(
            "inciting_incident",
            "inciting incident",
            "bring the obstacle",
            "The wolf arrives and blows at the first house.",
            "The straw house falls apart safely.",
            resolves="resolution",
        ),
        _beat(
            "attempt_one",
            "attempt",
            "show the first response",
            "The first two pigs run to the stick house.",
            "The siblings stay together.",
        ),
        _beat(
            "failure_one",
            "failure",
            "show a consequence",
            "The wolf blows again and the stick house shakes.",
            "The second plan is not strong enough.",
        ),
        _beat(
            "attempt_two",
            "attempt",
            "try a better plan",
            "The pigs build one brick house together.",
            "Cooperation creates a safe place.",
        ),
        _beat(
            "failure_two",
            "failure",
            "test the final plan",
            "The wolf tries the door, but the brick house stands.",
            "The pigs discover their plan works.",
        ),
        _beat(
            "turning_point",
            "turning point",
            "change the relationship",
            "The pigs invite the tired wolf to rest outside.",
            "The noisy visitor becomes calm.",
        ),
        _beat(
            "resolution",
            "resolution",
            "resolve the goal",
            "The pigs share a warm soup beside the safe house.",
            "The siblings are safe and kind together.",
        ),
        _beat(
            "review",
            "review",
            "repeat the learning pattern",
            "The pigs point to the strong brick house and repeat the pattern.",
            "The learning phrase is remembered.",
        ),
    ],
    ending="The pigs are safe, cooperate, and choose kindness.",
    recommended_learning=LearningRecommendation(
        pattern="This house is strong.", vocabulary=["house", "strong", "brick"]
    ),
)


LITTLE_RED_RIDING_HOOD = StoryBlueprint(
    story_id="little_red_riding_hood",
    title_zh="小红帽",
    title_en="Little Red Riding Hood",
    source_family="格林童话改编",
    adaptation_policy="保留送食物、森林迷路、识别危险、平安回家的主线；不呈现吞食或暴力。",
    characters=[
        StoryCharacter(character_id="red", name="Red", role="child", traits="kind, curious, wears a red hood"),
        StoryCharacter(character_id="grandma", name="Grandma", role="family", traits="warm, patient"),
        StoryCharacter(character_id="wolf", name="Wolf", role="trickster", traits="sneaky but nonviolent"),
    ],
    required_beats=[
        _beat(
            "setup",
            "setup",
            "introduce Red and her family",
            "Red packs a basket for Grandma.",
            "A caring delivery begins.",
        ),
        _beat(
            "desire",
            "desire",
            "set the destination",
            "Red promises to stay on the path to Grandma's house.",
            "She knows the safe plan.",
        ),
        _beat(
            "inciting_incident",
            "inciting incident",
            "introduce temptation",
            "The wolf asks Red to take a shortcut.",
            "Red leaves the clear path.",
            resolves="resolution",
        ),
        _beat(
            "attempt_one",
            "attempt",
            "follow the shortcut",
            "Red follows bright flowers and looks around.",
            "The forest path becomes confusing.",
        ),
        _beat(
            "failure_one",
            "failure",
            "show the cost of the choice",
            "Red cannot see Grandma's house.",
            "She feels worried and stops.",
        ),
        _beat(
            "attempt_two",
            "attempt",
            "use a safe strategy",
            "Red checks her map and calls for a trusted neighbor.",
            "Help points her back to the path.",
        ),
        _beat(
            "failure_two",
            "failure",
            "test her caution",
            "The wolf tries another trick, but Red does not open the gate.",
            "Red remembers the safety rule.",
        ),
        _beat(
            "turning_point",
            "turning point",
            "choose wisely",
            "Red waits with the neighbor until Grandma opens the door.",
            "The danger passes without a fight.",
        ),
        _beat(
            "resolution",
            "resolution",
            "complete the delivery",
            "Red gives Grandma the basket and hugs her.",
            "Family is together and safe.",
        ),
        _beat(
            "review",
            "review",
            "repeat the safety pattern",
            "Red points to the path and says the safe sentence.",
            "The safety lesson is remembered.",
        ),
    ],
    ending="Red reaches Grandma safely by staying with trusted adults and the clear path.",
    recommended_learning=LearningRecommendation(pattern="I stay on the path.", vocabulary=["path", "basket", "safe"]),
)


UGLY_DUCKLING = StoryBlueprint(
    story_id="ugly_duckling",
    title_zh="丑小鸭",
    title_en="The Ugly Duckling",
    source_family="安徒生童话改编",
    adaptation_policy="保留被误解、离开寻找归属、成长发现自我的主线；拒绝羞辱性标签，结尾强调尊重差异。",
    characters=[
        StoryCharacter(
            character_id="duckling", name="Ducky", role="protagonist", traits="gentle, thoughtful, different"
        ),
        StoryCharacter(character_id="swans", name="Swans", role="new friends", traits="kind, welcoming"),
        StoryCharacter(character_id="family", name="The Flock", role="old home", traits="confused, not cruel"),
    ],
    required_beats=[
        _beat(
            "setup",
            "setup",
            "introduce the duckling",
            "Ducky hatches beside the pond.",
            "Ducky begins life with the flock.",
        ),
        _beat(
            "desire",
            "desire",
            "make belonging the goal",
            "Ducky wants to play and belong with the others.",
            "Ducky reaches out for friendship.",
        ),
        _beat(
            "inciting_incident",
            "inciting incident",
            "create the problem",
            "The flock says Ducky looks different and walks away.",
            "Ducky feels alone and leaves the pond.",
            resolves="resolution",
        ),
        _beat(
            "attempt_one",
            "attempt",
            "search for a place",
            "Ducky visits a quiet garden and asks to join the animals.",
            "The garden is peaceful but not home.",
        ),
        _beat(
            "failure_one",
            "failure",
            "show uncertainty",
            "A cold wind makes Ducky hide under a leaf.",
            "Ducky needs a safe place to grow.",
        ),
        _beat(
            "attempt_two",
            "attempt",
            "continue growing",
            "Ducky practices swimming and follows the spring sunshine.",
            "Ducky becomes confident and strong.",
        ),
        _beat(
            "failure_two",
            "failure",
            "test self-belief",
            "Ducky sees a reflection and still feels unsure.",
            "Ducky has not yet recognized the change.",
        ),
        _beat(
            "turning_point",
            "turning point",
            "reveal identity",
            "Two swans invite Ducky to swim with them.",
            "Ducky discovers a graceful swan reflection.",
        ),
        _beat(
            "resolution",
            "resolution",
            "resolve belonging",
            "Ducky joins the swans and welcomes the old flock kindly.",
            "Ducky belongs while staying true to self.",
        ),
        _beat(
            "review",
            "review",
            "repeat the confidence pattern",
            "Ducky points to the pond and repeats the new sentence.",
            "The confidence lesson is remembered.",
        ),
    ],
    ending="Ducky finds belonging and learns that being different can be beautiful.",
    recommended_learning=LearningRecommendation(pattern="I can be myself.", vocabulary=["pond", "friend", "beautiful"]),
)

_CATALOG = {item.story_id: item for item in (THREE_LITTLE_PIGS, LITTLE_RED_RIDING_HOOD, UGLY_DUCKLING)}


def get_story_templates() -> list[StoryBlueprint]:
    return list(_CATALOG.values())


def get_story_template(story_id: str) -> StoryBlueprint:
    try:
        return _CATALOG[story_id]
    except KeyError as exc:
        raise ValueError(f"未知故事模板: {story_id}") from exc

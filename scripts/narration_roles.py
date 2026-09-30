"""Mark nonvisual spoken framing while preserving the original narration clock."""
import re

_THANKS = re.compile(r'(?:谢谢|感谢)(?:各位|大家|您的?|你们)?(?:的)?(?:观看|收看|收听|聆听|陪伴|支持|关注)|感谢大家$|谢谢大家$')
_WISH = re.compile(r'希望(?:今天|本次|这次|本期)(?:的)?(?:分享|介绍|讲解|内容)')
_GOAL = re.compile(r'(?:帮助|让|希望).*(?:知晓政策|用好政策|了解政策|有所帮助)')
_SIGNOFF = re.compile(r'(?:今天|本期)(?:的内容)?(?:就)?(?:介绍|分享|讲解)?到这里|下期再见|再见$')
_GREETING = re.compile(r'^(?:大家|各位(?:朋友|观众)?|朋友们)(?:上午|下午|晚上)?好[!！。，,]*$')
_FACTS = re.compile(r'\d|申请(?:需要|必须|应当|条件为)|材料(?:包括|包含|需要)|(?:需|应|要)(?:提交|携带|上报|复核)|(?:标准|金额|期限|年龄|等级)(?:为|是)|(?:办理|申请)(?:需要|必须|应当|地点|渠道|流程)|(?:服务|活动|机构|项目)(?:名称|叫)|(?:名为|称为)|(?:有疑问|咨询|联系).*(?:社区|街道|服务中心|居委会|村委会)')


def classify_cues(cues):
    """Provide conservative classifications for agent semantic review, not audio cuts.

    Adjacent fragmented closing clauses are considered together. Concrete facts
    mixed into a sign-off remain eligible for visual work and require review.
    """
    result = []
    wish_at = -100
    for position, cue in enumerate(cues):
        text = re.sub(r'\s+', '', cue['text'])
        wish = bool(_WISH.search(text))
        goal = bool(_GOAL.search(text)) and position-wish_at <= 2
        closing = bool(_THANKS.search(text) or _SIGNOFF.search(text) or wish or goal)
        greeting = bool(_GREETING.fullmatch(text))
        facts = bool(_FACTS.search(text))
        if wish:
            wish_at = position
        role, make_visual, reason = 'content', True, '实质讲解，按语义设计画面'
        if closing and facts:
            role, reason = 'mixed', '收尾语与实质信息混在一条，保留实质部分并进行语义复核'
        elif closing:
            role, make_visual, reason = 'closing', False, '感谢、祝愿或价值寄语，不生成画面文字及出场模块'
        elif greeting:
            role, make_visual, reason = 'greeting', False, '纯问候，不独立制作画面'
        result.append(dict(cue, visualRole=role, makeVisual=make_visual,
                           visualText=cue['text'] if make_visual else '',
                           visualReason=reason, needsSemanticReview=role == 'mixed'))
    return result

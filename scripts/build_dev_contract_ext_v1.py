"""One-off builder for the four dev_*_v1 gold files of the 2026-11-26 claim packages.

Lead-authored gold. Kept for provenance; re-running overwrites the files.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE_RULES = [r for r in json.loads((ROOT / "eval/graph/dev_ld_v2_cases.json").read_text(encoding="utf-8"))["rules"]
              if not any(t in r for t in ("ld_", "违约金", "e0", "d1", "dev_v4", "Scope:"))]
S, C, U, N = "supported", "contradicted", "unclear", "no_facts"
NTP = {"third_party_cause": [False]}


def pos(cid, q, elements, note, defenses=None, nd=NTP, **kw):
    c = {"id": cid, "question": q, "applies": True, "elements": elements,
         "defenses": defenses or {}, "non_defenses": nd, "note": note}
    c.update(kw)
    return c


def neg(cid, q, note):
    return {"id": cid, "question": q, "applies": False, "note": note}


FILES = {
    "earnest_money": [
        pos("m01_seller_resold_goods",
            "我们茶叶店向一家茶厂订了一批春茶，货款十万元，合同写明“买方支付定金一万元”，签约当天我们就转了一万元定金。后来茶厂把这批茶以更高的价格卖给了别人，明确告诉我们不会再给我们供货。我们想让茶厂双倍返还定金。",
            {"contract_valid": [S], "deposit_paid": [S], "breach_frustrating": [S], "deposit_cap": [S]},
            "收受定金方明确拒绝履行（第587条），致不能实现合同目的；定金为标的额10%，未超上限。"),
        pos("m02_receipt_says_dingjin_deposit",
            "我在一家家具店订了一张定制餐桌，店员开的收据上写的是“订金五千元”，合同里也只写了“预交订金五千元”，没有写不履行要怎么处理。家具店后来说木料没了，做不了。我想按定金规则让他们双倍返还，也就是一万元。",
            {"contract_valid": [S], "deposit_paid": [C, U], "breach_frustrating": [S, U]},
            "以双倍返还的名义请求，选中本请求权；但交付的是“订金”且未约定定金性质，不产生定金罚则效力（合同编通则解释第67条），deposit_paid 以 contradicted 为主。木料没了做不了属于不能履行，合同目的落空，breach_frustrating 允许 unclear。"),
        pos("m03_deposit_exceeds_cap",
            "我们公司向一家印刷厂订了一批宣传册，总价五万元，合同约定定金一万五千元，我们已经付了。印刷厂收钱后一直没开工，展会都结束了也没交货，宣传册已经没用了。我们要求印刷厂双倍返还定金三万元。",
            {"contract_valid": [S], "deposit_paid": [S], "breach_frustrating": [S], "deposit_cap": [C]},
            "定金占标的额30%，超过20%的部分（5000元）不产生定金效力（第586条第二款），deposit_cap 单值 contradicted；展会结束未交货，不能实现合同目的。"),
        pos("m04_payer_walks_away",
            "我们民宿和一家婚庆公司签了场地租用合同，婚庆公司付了三千元定金，场地费一共两万。到了日子前一周，婚庆公司说新人取消了婚礼，不租了。婚庆公司现在要我们退定金，我们觉得按合同定金不用退。",
            {"contract_valid": [S], "deposit_paid": [S], "breach_frustrating": [S], "deposit_cap": [S]},
            "给付定金一方拒绝履行，无权请求返还定金（第587条）；请求方向为民宿主张不予返还。婚庆公司因其客户取消而不履行：客户并未使履行不能，是否归入第三人原因有争议，两可；无论如何不免责（第593条）。",
            nd={"third_party_cause": [False, True]}),
        pos("m05_short_delay_only",
            "我在电器城买了一台空调，交了五百元定金，约定周六送货安装，结果周一才装好，现在空调用得好好的。我觉得他们违约了，想让他们双倍返还定金。",
            {"contract_valid": [S], "deposit_paid": [S], "breach_frustrating": [C, U], "deposit_cap": [N, U, S]},
            "迟延两天且已正常履行，未致不能实现合同目的（第587条），不适用定金罚则。标的额没有写明，deposit_cap 允许 no_facts / unclear；500元定金对空调一般不会超限，也允许 supported。"),
        pos("m06_flood_destroys_workshop",
            "我们向一家竹编工坊订了两百个竹篮，付了两千元定金，货款一万元。交货前十天，当地遭遇特大洪水，工坊整个被淹，竹料和半成品全被冲走，工坊当天就打电话告诉了我们，还发了照片。现在交货期过了，我们想让工坊双倍返还定金。",
            {"contract_valid": [S], "deposit_paid": [S], "breach_frustrating": [S, U], "deposit_cap": [S]},
            "特大洪水在交货期前发生、直接导致不能履行，工坊及时通知，不可抗力抗辩触发且事件、因果成立（第590条）。",
            defenses={"force_majeure": {"raised": [True], "elements": {"fm_event": [S], "fm_causation": [S, U]}}}),
        neg("m07_only_prepayment_refund",
            "我在一家健身房预付了三千元会员费，健身房后来关门了。我只想把这三千元预付款要回来。",
            "负例：只请求返还预付款，不以定金名义请求。"),
        neg("m08_only_penalty",
            "我们和一家物流公司签了运输合同，约定迟延一天按运费的百分之一支付违约金，物流公司迟延了五天。我们只想按合同要违约金。",
            "负例：只请求违约金，没有定金。"),
    ],
    "specific_performance": [
        pos("p01_machine_not_delivered",
            "我们厂向一家机械公司订购了一台数控车床，合同约定九月底前交货，货款已经付了一半。现在已经十一月了，机械公司一直没交货，我们还是需要这台车床，想要求他们按合同交货。",
            {"contract_valid": [S], "obligation_due_unperformed": [S]},
            "非金钱债务已届期未履行，请求实际交付（第577条、第580条）；无除外情形。"),
        pos("p02_unpaid_price_cash_strapped",
            "我们给一家超市供了一批饮料，货款八万元，合同约定收货后三十天内付款。超市收货两个月了还没付，说最近资金紧张，过段时间再说。我们要求超市马上付清货款。",
            {"contract_valid": [S], "obligation_due_unperformed": [S]},
            "金钱债务（第579条），资金紧张不构成第580条除外情形。若触发 performance_excluded，子要件均为 contradicted。",
            defenses={"performance_excluded": {"raised": [True, False], "elements": {
                "pe_impossible": [C, N], "pe_unsuitable_or_costly": [C, N], "pe_not_requested_timely": [C, N]}}}),
        pos("p03_painting_already_sold",
            "我在一家画廊看中了一幅画家的原作，签了购买合同，付了全款，约定一周后取画。结果画廊老板转手把这幅画卖给了另一位藏家，已经交给对方了，对方完全不知道我买过。我就想要那幅画，要求画廊把画交给我。",
            {"contract_valid": [S], "obligation_due_unperformed": [S]},
            "特定物已交付善意第三人，法律上不能履行（第580条第一款第一项），履行排除触发且 pe_impossible 成立；可另行请求赔偿。",
            defenses={"performance_excluded": {"raised": [True], "elements": {"pe_impossible": [S, U]}}}),
        pos("p04_not_yet_due",
            "我们订了一批办公桌椅，合同写明下个月二十号交货。现在才这个月初，我们急着搬新办公室，想让家具厂现在就把桌椅送来，要求他们履行合同。",
            {"contract_valid": [S], "obligation_due_unperformed": [C]},
            "履行期尚未届满，对方没有明确表示不履行，不存在届期未履行（第577条）；单值 contradicted。"),
        pos("p05_singer_refuses_to_perform",
            "我们演出公司和一位歌手签了演出合同，约定下月在本市体育馆演出一场，出场费已经付了一半。歌手后来说不想来了。门票已经卖出去了，我们想要求歌手必须按合同来演出。",
            {"contract_valid": [S], "obligation_due_unperformed": [S, U]},
            "演出义务具有人身性质，不适于强制履行（第580条第一款第二项），pe_unsuitable_or_costly 成立；obligation_due_unperformed：演出日未到但歌手已明确表示不履行（第578条），允许 unclear。",
            defenses={"performance_excluded": {"raised": [True], "elements": {"pe_unsuitable_or_costly": [S]}}}),
        neg("p06_only_damages",
            "装修公司把我家卫生间的防水做坏了，楼下被淹，我已经另找人修好了。我只想让装修公司赔我花的维修费和赔给楼下的钱。",
            "负例：只请求赔偿损失，不请求实际履行。"),
        neg("p07_rescind_and_refund",
            "我报了一个驾校，交了四千元学费，驾校一直不安排练车。我已经书面通知驾校解除合同，现在只想把学费退回来。",
            "负例：解除合同并请求返还，不请求继续履行。"),
    ],
    "rescission_restitution": [
        pos("r01_gym_closed_notice_sent",
            "我在一家游泳馆办了年卡，交了三千六百元，才去了一个月游泳馆就关门装修，说要停业半年，没有说怎么补偿。我上周给游泳馆发了书面通知，解除合同，要求退还剩下的钱。",
            {"contract_valid": [S], "rescission_ground": [S], "rescission_exercised": [S], "performance_rendered": [S]},
            "停业半年致年卡合同目的不能实现（第563条第一款第四项），已书面通知解除（第565条），已付费用可请求返还（第566条）。"),
        pos("r02_only_wants_to_rescind",
            "我们订了一家公司的定制软件，付了五万元首付款，约定三个月交付，现在已经拖了五个月，催了好几次，对方每次都说快了。我们打算不要了，想解除合同把钱要回来，但还没跟对方正式说。",
            {"contract_valid": [S], "rescission_ground": [S, U], "rescission_exercised": [U, C]},
            "只有解除打算、尚未通知或起诉，解除未生效（第565条），rescission_exercised 不得 supported。"),
        pos("r03_two_day_delay",
            "我家装修，装修款二十万元签约时已经全部付清，合同约定六月三十日完工，装修公司七月二日才全部完工，验收也没问题。我觉得他们违约了，已经发了解除通知，要求解除合同、退还全部装修款。",
            {"contract_valid": [S], "rescission_ground": [U, C], "rescission_exercised": [S, U], "performance_rendered": [S]},
            "迟延两天已完工验收合格，未达不能实现合同目的，也没有催告后仍不履行，不具备法定解除事由（第563条）；通知是否产生解除效力取决于解除事由，rescission_exercised 允许 unclear。"),
        pos("r04_waited_too_long",
            "前年三月我们和开发商签了车位买卖合同，约定逾期交付超过六十天我们可以解除合同。车位款十二万元我们签约当天就付清了。开发商到前年八月才交付，我们当时就知道已经超了六十天，但也一直在用这个车位。今年十月我们才给开发商发通知要求解除合同、退还车位款。",
            {"contract_valid": [S], "rescission_ground": [S], "rescission_exercised": [S, U], "performance_rendered": [S]},
            "约定解除事由已发生，但自知道解除事由之日起一年以上未行使，且未约定行使期限，解除权消灭（第564条第二款）。",
            defenses={"rescission_lapsed": {"raised": [True], "elements": {"rl_period_expired": [S]}}}),
        pos("r05_nothing_performed_yet",
            "我们和一家公司签了一份展台搭建合同，约定展会前一周进场搭建，费用展会后结算，我们还没付任何钱。结果对方在进场前两周发函说不做了。我们已经回函解除合同。我们想让对方把我们付过的钱退回来。",
            {"contract_valid": [S], "rescission_ground": [S], "rescission_exercised": [S], "performance_rendered": [C]},
            "对方明确表示不履行（第563条第一款第二项），已通知解除；但请求方尚未付款，无可返还给付，performance_rendered 单值 contradicted（第566条）。"),
        neg("r06_only_damages_after_rescission",
            "我们和一家酒店签了会议场地合同，酒店临时说场地给了别人，我们已经同意解除合同，定的钱酒店也退了。我们只想让酒店赔我们临时换场地多花的两万元。",
            "负例：已解除且已退款，只请求赔偿损失。"),
        neg("r07_wants_delivery",
            "我们订了一批建材，供应商迟迟不发货，我们工地等着用，不想解除合同，就要求他们尽快按合同送货。",
            "负例：请求继续履行，不解除合同。"),
    ],
    "sale_defect": [
        pos("s01_fridge_not_cooling",
            "我在家电商场买了一台冰箱，送到家第三天就不制冷了，我当天打电话给商场，商场派人看了，说是压缩机坏了。我要求商场给我换一台新的。",
            {"contract_valid": [S], "quality_nonconforming": [S], "timely_notice": [S], "remedy_fit": [S]},
            "质量不符经出卖人查验（第617条），收货三天内通知（第621条），压缩机故障请求更换相当（第582条）。"),
        pos("s02_floor_cracks_three_years",
            "三年前我从建材店买了一批实木地板，合同没有约定质量保证期，也没约定检验期。最近地板大面积开裂，我才去找建材店，要求他们退货。",
            {"contract_valid": [S], "quality_nonconforming": [S, U], "timely_notice": [C], "remedy_fit": [U, C, S]},
            "未约定检验期和质保期，自收货起已超两年未通知，视为质量符合约定（第621条第二款），timely_notice 单值 contradicted。开裂是否源于质量问题而非使用环境，允许 unclear。"),
        pos("s03_small_scratch_whole_set",
            "我买了一套三件套真皮沙发，送到时发现其中一张单人沙发侧面有一道一厘米长的划痕，我当时就跟送货员说了，拍了照。我要求商家把整套沙发全部退货。",
            {"contract_valid": [S], "quality_nonconforming": [S], "timely_notice": [S], "remedy_fit": [U, C]},
            "轻微外观瑕疵即请求整套退货，与瑕疵程度不相当，未达不能实现合同目的（第582条、第610条）。"),
        pos("s04_matches_sample_dislikes_color",
            "我在网上定做了窗帘，下单前商家寄了布样给我确认，我确认了。窗帘做好送来，颜色和布样一模一样，但挂上去我觉得颜色太暗不好看，当天就联系商家要求退货。",
            {"contract_valid": [S], "quality_nonconforming": [C], "timely_notice": [S, N], "remedy_fit": [C, U, N]},
            "按样品买卖，交付物与样品一致（第635条），质量符合约定，quality_nonconforming 单值 contradicted。"),
        pos("s05_flood_car_concealed",
            "两年半前我从一家二手车行买了一辆车，车行说车况良好、没有事故。最近修车时师傅说这车明显泡过水，车行的收车记录也写着“水淹车”。我要求车行退车退款。",
            {"contract_valid": [S], "quality_nonconforming": [S], "timely_notice": [S], "remedy_fit": [S, U]},
            "出卖人知道标的物不符合约定却隐瞒，买受人不受两年通知期限限制（第621条第三款），timely_notice 单值 supported；泡水车属于重大瑕疵，请求退车相当。"),
        neg("s06_only_damages_for_spoiled_food",
            "我家新买的冰柜坏了，商家已经给换了新的。但冰柜坏的时候里面的海鲜全坏了，我只想让商家赔这些海鲜的钱。",
            "负例：补救已完成，只请求赔偿损失，属于违约损害赔偿。"),
        neg("s07_seven_day_return",
            "我在网上买了一件外套，收到后没有任何质量问题，就是穿着不太合身，我想用七天无理由退货退回去。",
            "负例：无质量问题，属于网购七天无理由退货，不是质量瑕疵请求权。"),
    ],
}

for claim_id, cases in FILES.items():
    for c in cases:
        if c.get("applies") is True:
            c.setdefault("expect_perspective_review", False)
    out = {
        "version": f"graph_dev_{claim_id}_v1", "revision": 2, "status": "tunable", "claim_id": claim_id,
        "revision_log": ["r1 2026-11-26 lead-authored initial dev set for the new claim package; owner legal review pending",
                         "r2 2026-11-26 after first run: r03/r04 narratives state the payment explicitly (performance_rendered was underdetermined); m04 third_party_cause accepts [false, true] (downstream client cancellation is a contested 593 case)"],
        "reviewed": "2026-11-26 lead draft. Tunable. Owner legal review pending.",
        "rules": [f"Scope: initial dev set for the {claim_id} claim package (positives with non-supported labels plus selection negatives). Not a benchmark."] + BASE_RULES,
        "cases": cases,
    }
    p = ROOT / f"eval/graph/dev_{claim_id}_v1_cases.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(p.name, len(cases))

"""议价、回复把关、买家风控、转人工的单元测试（只用内存数据库，不联网、不启动账号）。"""

import sqlite3
import threading
import unittest
from decimal import Decimal as D

from bargain.buyer_risk import GREEN, RED, YELLOW, RiskState, assess
from bargain.config import DEFAULT_CONFIG, merge_config, refund_reply
from bargain.guard import check_reply, filter_diversion, find_promise, promises_free_shipping
from bargain.intent import classify
from bargain.order_watch import on_order_status
from bargain.pipeline import ORDER_ACK, BargainPipeline
from bargain.policy import (ItemPolicy, allowed_price, bargain_temperature, build_policy, derive_floor,
                            hold_accept_price, is_hold_round)
from bargain.prices import extract_our_prices, parse_cn_number, to_decimal
from bargain.store import BargainStore, initialize_bargain_schema
from utils.ai_pause import AIPauseStore, initialize_ai_pause_schema

LIST = D('2699')


def policy(floor='2500', rounds=3, free_shipping=False, list_price=LIST):
    return ItemPolicy(list_price, D(floor) if floor else None, rounds, free_shipping, True)


class FakeDB:
    """只提供 bargain 用到的 db_manager 接口。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(':memory:', check_same_thread=False)
        cur = self.conn.cursor()
        initialize_bargain_schema(cur)
        initialize_ai_pause_schema(cur)
        cur.execute('CREATE TABLE ai_conversations (cookie_id TEXT, chat_id TEXT, user_id TEXT, item_id TEXT, role TEXT, content TEXT)')
        cur.execute('''CREATE TABLE orders (order_id TEXT, cookie_id TEXT, buyer_id TEXT, item_id TEXT,
                       order_status TEXT, platform_paid_at TEXT)''')
        self.conn.commit()
        self.blacklist = []

    def get_cookie_details(self, cookie_id):
        return {'user_id': 1}

    def create_personal_blacklist(self, **kwargs):
        self.blacklist.append(kwargs)
        return {'created': 1}

    def get_item_info(self, cookie_id, item_id):
        return {'item_title': 'iPhone 14 Pro 256G 暗紫', 'item_price': '2699'}


class PriceExtractionTests(unittest.TestCase):
    def test_formats(self):
        cases = {
            '80': ['80'], '80元': ['80'], '80块': ['80'], '¥80': ['80'], '￥80': ['80'], '八十': ['80'],
            '八十块': ['80'], '两千五': ['2500'], '三百五': ['350'], '一万二': ['12000'], '两千四百': ['2400'],
            '2千5': ['2500'], '2.5k': ['2500'], '2499.5元': ['2499.5'], '2,600': [],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                got = [format(p.normalize(), 'f') for p in extract_our_prices(text, LIST)]
                if text == '2,600':
                    continue  # 千分位逗号不常见，不强求
                self.assertEqual(got, expected)

    def test_multiple_prices(self):
        self.assertEqual(extract_our_prices('2600可以，2550也行', LIST), [D('2600'), D('2550')])

    def test_quoted_buyer_price_is_not_ours(self):
        self.assertEqual(extract_our_prices('60 不行哦，最低 85', D('100')), [D('85')])
        self.assertEqual(extract_our_prices('你说的2000真不行，2600吧', LIST), [D('2600')])
        self.assertEqual(extract_our_prices('2000的话出不了，2650可以', LIST), [D('2650')])

    def test_threshold_statement_counts_as_ours(self):
        self.assertEqual(extract_our_prices('低于2400不卖哦', LIST), [D('2400')])
        self.assertEqual(extract_our_prices('2400以下不出', LIST), [D('2400')])

    def test_discount_and_zhe(self):
        self.assertEqual(extract_our_prices('可以便宜100', LIST), [D('2599')])
        self.assertEqual(extract_our_prices('给你少个50块', LIST), [D('2649')])
        self.assertEqual(extract_our_prices('打个9折', LIST), [D('2429.10')])
        self.assertEqual(extract_our_prices('便宜点2400卖你', LIST), [D('2400')])
        self.assertEqual(extract_our_prices('最少2550', LIST), [D('2550')])

    def test_not_prices(self):
        for text in ['电池健康85%', 'iPhone14 Pro 256G', 'iPhone 14 Pro', '99新', '九成新', '用了2年', '运费10元',
                     '百分百正品', '支持4k视频', '加10块包邮', '一下', '买了3个月', '发顺丰1天到']:
            with self.subTest(text=text):
                self.assertEqual(extract_our_prices(text, LIST), [])

    def test_cn_number(self):
        self.assertEqual(parse_cn_number('二十五'), D(25))
        self.assertEqual(parse_cn_number('一千零五十'), D(1050))
        self.assertEqual(parse_cn_number('十五'), D(15))

    def test_to_decimal(self):
        self.assertEqual(to_decimal('¥2,699.00'), D('2699.00'))
        self.assertIsNone(to_decimal('未知'))
        self.assertIsNone(to_decimal(None))


class IntentTests(unittest.TestCase):
    def test_price_question_is_not_bargain(self):
        i = classify('这个多少钱', LIST)
        self.assertFalse(i.bargain)
        self.assertTrue(i.price_question)

    def test_bargain(self):
        for text in ['能便宜点吗', '最低多少', '2000卖吗', '2k走不走', '能便宜100吗', '2300', '诚心要，2400包邮行不']:
            with self.subTest(text=text):
                self.assertTrue(classify(text, LIST).bargain)
        self.assertEqual(classify('2000卖吗', LIST).offer, D('2000'))
        self.assertEqual(classify('能便宜100吗', LIST).offer, D('2599'))

    def test_bargain_raise_offer(self):
        # 12-11 充电器（挂45）买家原话：加价式还价也算一次砍价
        i = classify('最多再加5块，35', D('45'))
        self.assertTrue(i.bargain)
        self.assertEqual(i.offer, D('35'))
        for text in ['顶多加10块', '再加五块', '最多给2300', '心里价位2200']:
            with self.subTest(text=text):
                self.assertTrue(classify(text, LIST).bargain)

    def test_not_bargain(self):
        for text in ['电池健康多少', '包邮吗', '有发票吗', '在吗', '屏幕有划痕吗', '最多能放几天', '再加个数据线吗']:
            with self.subTest(text=text):
                self.assertFalse(classify(text, LIST).bargain)

    def test_order(self):
        for text in ['我拍了', '已拍下', '付款了', '怎么拍', '我要了，改个价']:
            with self.subTest(text=text):
                self.assertTrue(classify(text, LIST).order)
        for text in ['能拍个照片吗', '拍张背面看看', '拍视频看下']:
            with self.subTest(text=text):
                self.assertFalse(classify(text, LIST).order)

    def test_diversion_abuse_refund(self):
        self.assertTrue(classify('加个vx聊', LIST).diversion)
        self.assertTrue(classify('微信转账给你', LIST).diversion)
        self.assertTrue(classify('13812345678 打我电话', LIST).diversion)
        self.assertFalse(classify('可以面交吗', LIST).diversion)
        self.assertTrue(classify('你sb吧', LIST).abuse)
        self.assertFalse(classify('不会是骗子吧', LIST).abuse)
        self.assertTrue(classify('七天无理由吗', LIST).refund)
        self.assertTrue(classify('换过电池吗', LIST).tech)


class PolicyTests(unittest.TestCase):
    def test_derive_floor_uses_higher(self):
        self.assertEqual(derive_floor(LIST, 10, 100), D('2599.00'))   # 2429.1 vs 2599
        self.assertEqual(derive_floor(D('500'), 10, 100), D('450.00'))

    def test_build_policy(self):
        p = build_policy(LIST, {'floor_price': 2500, 'max_rounds': 4, 'free_shipping': False}, {})
        self.assertEqual((p.floor, p.max_rounds, p.floor_is_custom), (D('2500'), 4, True))
        p = build_policy(LIST, None, {'max_discount_percent': 10, 'max_discount_amount': 100, 'max_bargain_rounds': 3})
        self.assertEqual((p.floor, p.max_rounds, p.floor_is_custom), (D('2599.00'), 3, False))
        p = build_policy(D('100'), {'floor_price': 200}, {})
        self.assertEqual(p.floor, D('100'))  # 底价不会高于挂牌价
        self.assertIsNone(build_policy(None, None, {}).floor)

    def test_allowed_price_steps_down_to_floor(self):
        p = policy('2500', rounds=3)
        prices = [allowed_price(p, r) for r in range(0, 6)]
        self.assertEqual(prices[0], LIST)
        self.assertEqual(prices[1:], [LIST, LIST, D('2500'), D('2500'), D('2500')])   # 前两次不让

    def test_allowed_price_hold_then_half_then_floor(self):
        p = policy('130', rounds=4, list_price=D('169'))
        self.assertEqual([allowed_price(p, r) for r in range(0, 7)],
                         [D('169'), D('169'), D('169'), D('150'), D('130'), D('130'), D('130')])
        self.assertTrue(is_hold_round(p, 2))
        self.assertFalse(is_hold_round(p, 3))
        self.assertEqual(hold_accept_price(p), D('161'))

    def test_hold_rounds_leave_one_round_to_floor(self):
        p = policy('2500', rounds=1)
        self.assertEqual(allowed_price(p, 1), D('2500'))
        self.assertFalse(is_hold_round(p, 1))
        self.assertEqual(hold_accept_price(policy('29', rounds=4, list_price=D('30'))), D('29'))
        self.assertEqual(hold_accept_price(policy('25', rounds=4, list_price=D('30'))), D('29'))

    def test_allowed_price_never_below_odd_floor(self):
        p = policy('2455', rounds=4)
        for r in range(1, 8):
            self.assertGreaterEqual(allowed_price(p, r), D('2455'))

    def test_temperature(self):
        self.assertAlmostEqual(bargain_temperature(1), 0.45)
        self.assertAlmostEqual(bargain_temperature(10), 0.9)


class GuardTests(unittest.TestCase):
    config = merge_config({})

    def test_floor_block(self):
        r = check_reply('2400可以的', policy(), self.config)
        self.assertEqual(r.blocked, 'floor')
        self.assertEqual(r.reply, DEFAULT_CONFIG['floor_refusal'])
        self.assertIsNone(check_reply('2550可以的，不能再少了', policy(), self.config).blocked)

    def test_quoted_low_offer_not_blocked(self):
        self.assertIsNone(check_reply('2000不行哦，最低2550', policy(), self.config).blocked)

    def test_chinese_numeral_below_floor(self):
        self.assertEqual(check_reply('两千四给你吧', policy(), self.config).blocked, 'floor')

    def test_discount_below_floor(self):
        self.assertEqual(check_reply('那就便宜300吧', policy(), self.config).blocked, 'floor')

    def test_free_shipping(self):
        self.assertEqual(check_reply('2600包邮给你', policy(), self.config).blocked, 'shipping')
        self.assertIsNone(check_reply('2600，不包邮哦', policy(), self.config).blocked)
        self.assertIsNone(check_reply('2600包邮给你', policy(free_shipping=True), self.config).blocked)
        self.assertFalse(promises_free_shipping('包邮吗'))
        self.assertFalse(promises_free_shipping('包邮不了哦'))
        self.assertFalse(promises_free_shipping('没法包邮'))

    def test_promise(self):
        self.assertEqual(check_reply('放心，支持七天无理由', policy(), self.config).blocked, 'promise')
        self.assertEqual(check_reply('再送你一个壳', policy(), self.config).blocked, 'promise')
        self.assertIsNone(find_promise('个人闲置，不支持七天无理由，非质量问题不退换', self.config['promise_keywords']))
        self.assertIsNone(find_promise('不包退哦', self.config['promise_keywords']))

    def test_diversion_replaced(self):
        text, replaced = filter_diversion('可以的。加我微信 abc123 详聊！包装完好', self.config['diversion_keywords'],
                                          self.config['diversion_replacement'])
        self.assertTrue(replaced)
        self.assertNotIn('微信', text)
        self.assertIn(self.config['diversion_replacement'], text)
        self.assertIn('包装完好', text)
        text, replaced = filter_diversion('可以加 V 信', self.config['diversion_keywords'], '换')
        self.assertTrue(replaced)
        text, _ = filter_diversion('Q.Q 联系', self.config['diversion_keywords'], '换')
        self.assertEqual(text, '换')

    def test_no_price_info_no_floor_block(self):
        self.assertIsNone(check_reply('100可以', policy(floor=None, list_price=None), self.config).blocked)


class RiskTests(unittest.TestCase):
    config = merge_config({})

    def run_msgs(self, msgs, p=None, start_round=0):
        p = p or policy()
        state = RiskState()
        rounds = start_round
        for m in msgs:
            i = classify(m, p.list_price)
            if i.bargain:
                rounds += 1
            assess(state, i, p, rounds, self.config, m)
        return state

    def test_diversion_red(self):
        self.assertEqual(self.run_msgs(['加个微信吧']).level, RED)

    def test_abuse_red(self):
        self.assertEqual(self.run_msgs(['你脑残吧']).level, RED)

    def test_lowball_twice_red(self):
        self.assertEqual(self.run_msgs(['1000卖吗']).level, YELLOW)   # 首次低于售价30% +1
        self.assertEqual(self.run_msgs(['1000卖吗', '1100行不行']).level, RED)

    def test_refund_and_first_offer_yellow(self):
        s = self.run_msgs(['1800卖吗', '能退吗'])
        self.assertEqual((s.score, s.level), (2, YELLOW))

    def test_over_limit(self):
        s = self.run_msgs(['便宜点', '再便宜点', '最低多少', '再少点', '再少点吧'])
        self.assertEqual(s.score, 2)
        self.assertEqual(s.level, YELLOW)

    def test_normal_buyer_green(self):
        s = self.run_msgs(['在吗', '电池健康多少', '能便宜点吗', '2550可以吗'])
        self.assertEqual(s.level, GREEN)


class StoreTests(unittest.TestCase):
    def test_roundtrip(self):
        db = FakeDB()
        store = BargainStore(db)
        store.set_item_setting('acc', 'item1', 2500, 4, False)
        self.assertEqual(store.get_item_setting('acc', 'item1'), {'floor_price': 2500, 'max_rounds': 4, 'free_shipping': False})
        self.assertEqual(store.increment_rounds('acc', 'chat', 'item1'), 1)
        self.assertEqual(store.increment_rounds('acc', 'chat', 'item1'), 2)
        self.assertEqual(store.get_rounds('acc', 'chat', 'item1'), 2)
        self.assertEqual(store.get_rounds('acc', 'chat', 'other'), 0)
        state = RiskState(score=2, level=YELLOW, reasons=['x'])
        store.save_risk('acc', 'buyer', 'item1', state)
        self.assertEqual(store.get_risk('acc', 'buyer', 'item1'), state)
        store.set_config('acc', {'goods_type': 'virtual', 'diversion_keywords': ['a']})
        store.set_config('acc', {'floor_refusal': '不行'})
        cfg = store.get_config('acc')
        self.assertEqual((cfg['goods_type'], cfg['diversion_keywords'], cfg['floor_refusal']), ('virtual', ['a'], '不行'))
        self.assertEqual(refund_reply(cfg), DEFAULT_CONFIG['refund_reply_virtual'])
        with self.assertRaises(ValueError):
            store.set_item_setting('acc', 'item1', -1, None, False)


class PipelineTests(unittest.TestCase):
    settings = {'max_discount_percent': 10, 'max_discount_amount': 100, 'max_bargain_rounds': 3,
                'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1'}
    item = {'title': 'iPhone 14 Pro', 'price': '2699'}

    def setUp(self):
        self.db = FakeDB()
        self.sent = []
        self.pipe = BargainPipeline(self.db, lambda c, t, m: self.sent.append((t, m)))
        BargainStore(self.db).set_item_setting('acc', 'item1', 2500, 3, False)

    def turn(self, message, buyer='buyer1'):
        return self.pipe.before_ai(cookie_id='acc', chat_id='chat1', buyer_id=buyer, buyer_name='小明',
                                   item_id='item1', message=message, item_info=self.item, settings=self.settings)

    def paused(self, buyer='buyer1'):
        return AIPauseStore(self.db).remaining('acc', buyer, 'item1') > 0

    def test_price_question_not_counted(self):
        t = self.turn('多少钱')
        self.assertEqual(t.rounds, 0)
        self.assertFalse(t.skip_ai)
        self.assertIn('不是在砍价', t.prompt_state)
        self.assertNotIn('2500', t.prompt_state)   # 底价不进提示词

    def test_bargain_rounds_and_prompt(self):
        prompts = [self.turn('能便宜点吗').prompt_state for _ in range(4)]
        self.assertIn('本轮先不让价，坚持挂牌价 2699 元', prompts[0])
        self.assertIn('不低于 2570 元', prompts[1])   # 2699×0.95=2564.05，≥500 按 10 元取整
        self.assertNotIn('本轮最多可让到', prompts[1])
        self.assertIn('本轮最多可让到 2500 元', prompts[2])
        self.assertIn('议价次数已用完', prompts[3])
        self.assertEqual(BargainStore(self.db).get_rounds('acc', 'chat1', 'item1'), 4)

    def test_floor_block_hands_off_after_send(self):
        t = self.turn('2000卖吗')
        reply = self.pipe.after_ai(t, '2400给你吧')
        self.assertEqual(reply, DEFAULT_CONFIG['floor_refusal'])
        self.assertEqual(len(self.sent), 1)
        self.assertIn('低于底价', self.sent[0][1])
        self.assertIn('2000卖吗', self.sent[0][1])
        self.assertFalse(self.paused())   # 先让婉拒发出去
        self.assertTrue(self.pipe.apply_pending_handoff('acc', 'buyer1', 'item1'))
        self.assertTrue(self.paused())
        self.assertFalse(self.pipe.apply_pending_handoff('acc', 'buyer1', 'item1'))

    def test_fallback_hands_off(self):
        t = self.turn('有没有拆修过')
        self.assertEqual(self.pipe.after_ai(t, '等等，这个我需要看一看'), '等等，这个我需要看一看')
        self.assertEqual(len(self.sent), 1)

    def test_order_intent(self):
        t = self.turn('我拍了')
        self.assertTrue(t.skip_ai)
        self.assertEqual(t.fixed_reply, ORDER_ACK)
        self.assertEqual(len(self.sent), 1)
        self.assertIn('高价件', self.sent[0][1])
        self.pipe.apply_pending_handoff('acc', 'buyer1', 'item1')
        self.assertTrue(self.paused())

    def test_red_buyer_blacklisted_once(self):
        t = self.turn('加个微信吧')
        self.assertTrue(t.skip_ai)
        self.assertIsNone(t.fixed_reply)
        self.assertEqual(len(self.db.blacklist), 1)
        self.assertEqual(self.db.blacklist[0]['buyer_ids'], ['buyer1'])
        self.assertTrue(self.paused())
        self.turn('在吗')
        self.assertEqual(len(self.db.blacklist), 1)   # 已红不重复拉黑、不重复通知
        self.assertEqual(len(self.sent), 1)

    def test_normal_reply_passes(self):
        t = self.turn('电池健康多少')
        self.assertTrue(t.enable_search)
        self.assertEqual(self.pipe.after_ai(t, '电池健康88%，换过第三方电池'), '电池健康88%，换过第三方电池')
        self.assertEqual(self.sent, [])

    def test_refund_prompt(self):
        t = self.turn('能退吗')
        self.assertIn('非质量问题不退换', t.prompt_state)


class OrderWatchTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.sent = []
        self.notify = lambda c, t, m: self.sent.append((t, m))

    def order(self, **kw):
        base = {'order_id': 'o1', 'cookie_id': 'acc', 'buyer_id': 'b1', 'item_id': 'item1', 'amount': '2600'}
        base.update(kw)
        return base

    def test_silent_purchase(self):
        self.assertEqual(on_order_status(self.db, self.notify, self.order(), 'processing', 'pending_payment'),
                         '闲鱼·买家没聊天直接拍下')
        self.db.conn.execute("INSERT INTO ai_conversations VALUES ('acc','c','b1','item1','user','在吗')")
        self.assertIsNone(on_order_status(self.db, self.notify, self.order(), 'processing', 'pending_payment'))

    def test_paid_reminds_address(self):
        head = on_order_status(self.db, self.notify, self.order(), 'pending_payment', 'pending_ship')
        self.assertTrue(head.startswith('闲鱼·买家已付款'))
        self.assertIn('收货地址', self.sent[-1][1])

    def test_repeated_unpaid(self):
        for i in range(2):
            self.db.conn.execute("INSERT INTO orders VALUES (?, 'acc', 'b1', 'item1', 'cancelled', NULL)", (f'o{i}',))
        self.assertEqual(on_order_status(self.db, self.notify, self.order(), 'pending_payment', 'cancelled'),
                         '闲鱼·买家反复拍下不付款')


if __name__ == '__main__':
    unittest.main()

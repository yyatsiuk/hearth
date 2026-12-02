"""Character variants used in Chinese place names, for comparison of visible text only."""

import re

# One printed character maps to one character, so names can be compared without
# transliterating sounds, guessing aliases or changing source and history offsets.
_PAIRS = """
亞亚 倫伦 儀仪 凱凯 劍剑 勞劳 區区 華华 萬万 喬乔 國国 園园 堅坚 塊块 場场
壩坝 壯壮 壽寿 奧奥 寧宁 寶宝 將将 爾尔 峽峡 島岛 嶺岭 巒峦 廣广 莊庄
庫库 廟庙 慶庆 懷怀 揚扬 撫抚 敘叙 晉晋 東东 楊杨 楓枫 樓楼 樹树
橋桥 歐欧 歷历 漢汉 濟济 濤涛 濱滨 灣湾 烏乌 熱热 燈灯 營营 獅狮 現现 瑪玛
環环 瓊琼 畢毕 畫画 盤盘 盧卢 礦矿 禮礼 維维 納纳 紐纽
紹绍 綠绿 羅罗 聖圣 聯联 脈脉 臺台 興兴 舊旧 蓋盖 蘇苏 蘭兰 薩萨
藍蓝 藝艺 號号 蘆芦 處处 衛卫 見见 覺觉 諾诺 貝贝 賓宾 賽赛 趙赵 車车
達达 遼辽 邁迈 鄉乡 鄧邓 郵邮 鄭郑 釋释 銀银 銅铜 錫锡 鎮镇 鏡镜
鐵铁 長长 門门 關关 陝陕 陽阳 陰阴 陳陈 陸陆 隊队 雙双 雲云 電电 靈灵
頂顶 順顺 頓顿 領领 風风 飛飞 館馆 馬马 魯鲁 鳥鸟 鳳凤 鴨鸭 鶴鹤 鹽盐
麗丽 麥麦 黃黄 齊齐 龍龙 龜龟
"""
_VARIANTS = str.maketrans({pair[0]: pair[1] for pair in _PAIRS.split()})
_KANA_HANGUL = re.compile(r"[ぁ-ヿㇰ-ㇿ가-힣]")


def chinese_question(query: str) -> bool:
    return not query.isascii() and not _KANA_HANGUL.search(query)


def fold_han(text: str) -> str:
    return text.translate(_VARIANTS)

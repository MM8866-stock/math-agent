"""试卷与来源元数据的确定性提取与规范化（年份、精确到区的地区、年级、学期、考试类型）。"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re

from pydantic import BaseModel, ConfigDict, Field

from app.services.subjects import extract_explicit_grades

logger = logging.getLogger(__name__)


class ZjwRawClassification(BaseModel):
    """详情页与离线抓取共用的原值边界。拒绝超长和 NUL，不转换原文。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)

    grade: str | None = Field(default=None, max_length=64, pattern=r"^[^\x00]*$")
    exam_type: str | None = Field(default=None, max_length=128, pattern=r"^[^\x00]*$")
    province: str | None = Field(default=None, max_length=128, pattern=r"^[^\x00]*$")
    info_date: str | None = Field(default=None, max_length=32, pattern=r"^[^\x00]*$")


ZJW_EXAM_TYPE_MAP = {
    "期中": "期中",
    "期末": "期末",
    "一模": "一模",
    "二模": "二模",
    "三模": "三模",
    "模拟预测": "模拟预测",
    "高考真题": "高考真题",
    "阶段检测": "阶段检测",
    "专题练习": "专题练习",
    "开学考试": "开学考试",
    "一轮复习": "一轮复习",
    "二轮复习": "二轮复习",
    "学业考试": "学业水平考试",
    "学业考试模拟": "模拟预测",
    "学业水平考试": "学业水平考试",
    "强基计划": "强基计划",
}

SHANGHAI_DISTRICTS: tuple[str, ...] = (
    "上海黄浦区",
    "上海徐汇区",
    "上海长宁区",
    "上海静安区",
    "上海普陀区",
    "上海虹口区",
    "上海杨浦区",
    "上海闵行区",
    "上海宝山区",
    "上海嘉定区",
    "上海浦东新区",
    "上海金山区",
    "上海松江区",
    "上海青浦区",
    "上海奉贤区",
    "上海崇明区",
)

_DISTRICT_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("浦东新区", "上海浦东新区"),
    ("黄浦区", "上海黄浦区"),
    ("徐汇区", "上海徐汇区"),
    ("长宁区", "上海长宁区"),
    ("静安区", "上海静安区"),
    ("普陀区", "上海普陀区"),
    ("虹口区", "上海虹口区"),
    ("杨浦区", "上海杨浦区"),
    ("闵行区", "上海闵行区"),
    ("宝山区", "上海宝山区"),
    ("嘉定区", "上海嘉定区"),
    ("金山区", "上海金山区"),
    ("松江区", "上海松江区"),
    ("青浦区", "上海青浦区"),
    ("奉贤区", "上海奉贤区"),
    ("崇明区", "上海崇明区"),
    ("卢湾区", "上海黄浦区"),
    ("闸北区", "上海静安区"),
    ("南汇区", "上海浦东新区"),
    ("浦东", "上海浦东新区"),
    ("黄浦", "上海黄浦区"),
    ("徐汇", "上海徐汇区"),
    ("长宁", "上海长宁区"),
    ("静安", "上海静安区"),
    ("普陀", "上海普陀区"),
    ("虹口", "上海虹口区"),
    ("杨浦", "上海杨浦区"),
    ("闵行", "上海闵行区"),
    ("宝山", "上海宝山区"),
    ("嘉定", "上海嘉定区"),
    ("金山", "上海金山区"),
    ("松江", "上海松江区"),
    ("青浦", "上海青浦区"),
    ("奉贤", "上海奉贤区"),
    ("崇明", "上海崇明区"),
    ("卢湾", "上海黄浦区"),
    ("闸北", "上海静安区"),
    ("南汇", "上海浦东新区"),
)

# 仅收录已核验的上海高中校名及分校归属；最长前缀优先匹配，防止分校误归主校。
_SCHOOL_DISTRICTS: tuple[tuple[str, str], ...] = tuple(
    sorted(
        {
            # 分校（须优先于主校）
            "华东师范大学第二附属中学紫竹": "上海闵行区",
            "华东师范大学第二附属中学宝山": "上海宝山区",
            "华东师范大学第二附属中学普陀": "上海普陀区",
            "华东师范大学第二附属中学松江": "上海松江区",
            "上海交通大学附属中学嘉定分校": "上海嘉定区",
            "上海交通大学附属中学闵行分校": "上海闵行区",
            "上海交通大学附属中学浦东实验": "上海浦东新区",
            "交大附中嘉定分校": "上海嘉定区",
            "交大附中闵行分校": "上海闵行区",
            "复旦大学附属中学青浦分校": "上海青浦区",
            "复旦大学附属中学浦东分校": "上海浦东新区",
            "复旦大学附属中学徐汇分校": "上海徐汇区",
            "向明中学浦江": "上海闵行区",
            "七宝中学浦江": "上海闵行区",
            "上海师范大学附属中学闵行": "上海闵行区",
            "上海师范大学附属中学宝山": "上海宝山区",
            "上海师范大学附属第二实验": "上海静安区",
            "华东师范大学松江实验": "上海松江区",
            "华东师范大学附属天山": "上海长宁区",
            "华东师范大学附属进华": "上海普陀区",
            "华东师范大学附属东昌": "上海浦东新区",
            "华东师范大学附属周浦": "上海浦东新区",
            "华东师范大学周浦": "上海浦东新区",
            "华师范大学附属周浦": "上海浦东新区",
            "华东师范大学张江实验": "上海浦东新区",
            "上海师范大学附属外国语": "上海松江区",
            "上海师大附外": "上海松江区",
            "上海大学市北附属": "上海静安区",
            "上海大学附属嘉定": "上海嘉定区",
            "华东政法大学附属松江": "上海松江区",
            "东华大学附属奉贤致远": "上海奉贤区",
            "东华大学附属松江": "上海松江区",
            "上海财经大学附属北郊": "上海虹口区",
            "上海师范大学第二附属": "上海金山区",
            "同济大学第二附属中学": "上海普陀区",
            "同济大学第一附属中学": "上海杨浦区",
            "复旦大学附属复兴中学": "上海虹口区",
            "上海外国语大学附属大境中学": "上海黄浦区",
            "上海外国语大学附属外国语": "上海虹口区",
            "外国语大学附属外国语": "上海虹口区",
            "上海外国语大学附属中学": "上海虹口区",
            "上海外国语大学附属大境": "上海黄浦区",
            "上海师范大学附属中学": "上海徐汇区",
            "上海市师范大学附属中学": "上海徐汇区",
            "上海交通大学附属中学": "上海杨浦区",
            "上海交通大学附属": "上海杨浦区",
            "复旦大学附属中学": "上海杨浦区",
            "华东师范大学第二附属中学": "上海浦东新区",
            "华东师范大学第一附属中学": "上海虹口区",
            "华东师范大学第三附属中学": "上海金山区",
            "上海理工大学附属储能中学": "上海黄浦区",
            "上海理工大学附属中学": "上海杨浦区",
            "上海海洋大学附属大团高级中学": "上海浦东新区",
            "上海海事大学附属北蔡高级中学": "上海浦东新区",
            "海事大学附属北蔡高级中学": "上海浦东新区",
            "上海应用技术大学附属奉贤奉城": "上海奉贤区",
            "上海立信会计金融学院附属高行": "上海浦东新区",
            "上海第二工业大学附属龚路中学": "上海浦东新区",
            "上海音乐学院附属安师实验": "上海普陀区",
            "上海音乐学院安师实验": "上海普陀区",
            "上海财经大学附属中学": "上海杨浦区",
            "上海戏剧学院附属高级中学": "上海静安区",
            "华东政法大学附属中学": "上海长宁区",
            "同济大学附属七一中学": "上海静安区",
            "同济大学附属澄衷中学": "上海虹口区",
            "上海大学附属中学": "上海宝山区",
            "交通大学附属中学": "上海杨浦区",
            "市南中学": "上海黄浦区",
            "复旦附中": "上海杨浦区",
            "交大附中": "上海杨浦区",
            "华师大二附中": "上海浦东新区",
            "华二附中": "上海浦东新区",
            "华师大一附中": "上海虹口区",
            "华师大三附中": "上海金山区",
            # 杨浦区
            "控江中学": "上海杨浦区",
            "同济一附中": "上海杨浦区",
            "同济中学": "上海杨浦区",
            "复旦实验": "上海杨浦区",
            "中原中学": "上海杨浦区",
            "市东实验": "上海杨浦区",
            # 浦东新区
            "建平中学": "上海浦东新区",
            "进才中学": "上海浦东新区",
            "进才实验": "上海浦东新区",
            "上海市实验学校": "上海浦东新区",
            "上海实验学校": "上海浦东新区",
            "洋泾中学": "上海浦东新区",
            "高桥中学": "上海浦东新区",
            "川沙中学": "上海浦东新区",
            "东昌中学": "上海浦东新区",
            "三林中学": "上海浦东新区",
            "周浦中学": "上海浦东新区",
            "大团高级中学": "上海浦东新区",
            "上南中学": "上海浦东新区",
            "杨思高级中学": "上海浦东新区",
            "建平世纪中学": "上海浦东新区",
            "建平新世纪中学": "上海浦东新区",
            "陆行中学": "上海浦东新区",
            "北蔡中学": "上海浦东新区",
            "新场中学": "上海浦东新区",
            "香山中学": "上海浦东新区",
            "文建中学": "上海浦东新区",
            "尚德实验": "上海浦东新区",
            "民远高级中学": "上海浦东新区",
            "高行中学": "上海浦东新区",
            "龚路中学": "上海浦东新区",
            "洋恒高级中学": "上海浦东新区",
            # 徐汇区
            "上海市上海中学": "上海徐汇区",
            "上海中学": "上海徐汇区",
            "南洋模范中学": "上海徐汇区",
            "南模中学": "上海徐汇区",
            "位育中学": "上海徐汇区",
            "西南位育中学": "上海徐汇区",
            "西南高级中学": "上海徐汇区",
            "第二中学": "上海徐汇区",
            "中国中学": "上海徐汇区",
            "南洋中学": "上海徐汇区",
            "第四中学": "上海徐汇区",
            "零陵中学": "上海徐汇区",
            # 黄浦区
            "格致中学": "上海黄浦区",
            "大同中学": "上海黄浦区",
            "向明中学": "上海黄浦区",
            "敬业中学": "上海黄浦区",
            "光明中学": "上海黄浦区",
            "大境中学": "上海黄浦区",
            "五爱高级中学": "上海黄浦区",
            "比乐中学": "上海黄浦区",
            "金陵中学": "上海黄浦区",
            "第八中学": "上海黄浦区",
            "永昌中学": "上海黄浦区",
            # 静安区
            "市西中学": "上海静安区",
            "育才中学": "上海静安区",
            "市北中学": "上海静安区",
            "风华中学": "上海静安区",
            "新中高级中学": "上海静安区",
            "回民中学": "上海静安区",
            "彭浦中学": "上海静安区",
            "久隆模范中学": "上海静安区",
            "第六十中学": "上海静安区",
            "向东中学": "上海静安区",
            "民立中学": "上海静安区",
            "田家炳中学": "上海静安区",
            "扬波中学": "上海静安区",
            "同洲模范学校": "上海静安区",
            "华东模范中学": "上海静安区",
            # 长宁区
            "延安中学": "上海长宁区",
            "第三女子中学": "上海长宁区",
            "第三子女中学": "上海长宁区",
            "复旦中学": "上海长宁区",
            "仙霞高级中学": "上海长宁区",
            "建青实验": "上海长宁区",
            "新虹桥中学": "上海长宁区",
            "西郊中学": "上海长宁区",
            # 普陀区
            "曹杨第二中学": "上海普陀区",
            "曹杨二中": "上海普陀区",
            "曹杨中学": "上海普陀区",
            "晋元高级中学": "上海普陀区",
            "宜川中学": "上海普陀区",
            "桃浦中学": "上海普陀区",
            "甘泉外国语": "上海普陀区",
            "长征中学": "上海普陀区",
            "培佳双语": "上海普陀区",
            # 虹口区
            "复兴高级中学": "上海虹口区",
            "复兴中学": "上海虹口区",
            "北虹高级中学": "上海虹口区",
            "继光高级中学": "上海虹口区",
            # 闵行区
            "七宝中学": "上海闵行区",
            "莘庄中学": "上海闵行区",
            "文来中学": "上海闵行区",
            "文来高中": "上海闵行区",
            "文绮中学": "上海闵行区",
            "田园高级中学": "上海闵行区",
            "交大南洋中学": "上海闵行区",
            "圣华紫竹": "上海闵行区",
            # 宝山区
            "行知中学": "上海宝山区",
            "行知实验": "上海宝山区",
            "吴淞中学": "上海宝山区",
            "顾村中学": "上海宝山区",
            "通河中学": "上海宝山区",
            "高境第一中学": "上海宝山区",
            "罗店中学": "上海宝山区",
            "华曜高级中学": "上海宝山区",
            # 嘉定区
            "安亭高级中学": "上海嘉定区",
            "封浜高级中学": "上海嘉定区",
            # 金山区
            "张堰中学": "上海金山区",
            "风范中学": "上海金山区",
            # 松江区
            "松江二中": "上海松江区",
            "九峰实验": "上海松江区",
            "西外外国语": "上海松江区",
            # 青浦区
            "朱家角中学": "上海青浦区",
            "东鼎外国语": "上海青浦区",
            # 奉贤区
            "曙光中学": "上海奉贤区",
            "致远高级中学": "上海奉贤区",
            # 崇明区
            "扬子中学": "上海崇明区",
        }.items(),
        key=lambda kv: -len(kv[0]),
    )
)

_NON_SHANGHAI_PREFIXES: tuple[tuple[str, str], ...] = (
    ("湖北省武汉", "湖北武汉"),
    ("武汉", "湖北武汉"),
    ("湖北", "湖北"),
    ("江苏", "江苏"),
    ("浙江", "浙江"),
    ("广东", "广东"),
    ("北京", "北京"),
    ("天津", "天津"),
)

_FALL_YEAR_HINTS = ("上学期", "第一学期", "9月", "10月", "11月", "12月", "1月", "开学", "摸底", "初态", "一模")
_SPRING_YEAR_HINTS = ("下学期", "第二学期", "3月", "4月", "5月", "6月", "二模", "三模")


@dataclass(frozen=True)
class PaperMetadataInference:
    """从试卷标题、详情页信息卡与来源清单推导的结构化元数据。"""

    exam_year: int | None = None
    region: str | None = None
    school: str | None = None
    grade: str | None = None
    semester: str | None = None
    exam_type: str | None = None


_SHANGHAI_DISTRICT_PREFIX_RE = re.compile(
    r"^(?:黄浦|徐汇|长宁|静安|普陀|虹口|杨浦|闵行|宝山|嘉定|浦东新|金山|松江|青浦|奉贤|崇明)区"
)
_LEADING_TAG_RE = re.compile(r"^(?:【[^】]*】|\[[^\]]*\]|（[^）]*）|\([^)]*\))\s*")
_LEADING_YEAR_TERM_RE = re.compile(
    r"^(?:"
    r"(?:20\d{2}(?:\s*[-–—~至]\s*20\d{2})?\s*(?:学年度|学年|年|届))"
    r"(?:\s*(?:第[一二]学期|[上下]学期))?"
    r"|第[一二]学期"
    r"|[上下]学期"
    r")\s*"
)
_HEAD_STOP_RE = re.compile(
    r"(?:20\d{2}|高[一二三]|[上下]学期|第[一二]学期|月考|期中|期末|[一二三]模|模拟|调研|检测|测试|试题|试卷|练习|开学|寒假|暑假|强基|能力|学业|复习|专题|汇编|压轴|冲刺)"
)
_JOINT_HEAD_RE = re.compile(
    r"(?:、|部分(?:学校|中学|重点)|重点中学|联考|联合|协作|共同体|联盟|片区|名校|多校|[两二三四五六七八九十]校|各区|全市|等\d*所?校)"
)
_GENERIC_SCHOOL_DENYLIST = frozenset(
    {
        "普通高中",
        "普通高级中学",
        "普通高等中学",
        "重点中学",
        "重点高中",
        "高级中学",
        "实验中学",
        "实验学校",
        "初级中学",
        "完全中学",
        "民办中学",
        "民办学校",
        "国际学校",
        "职业学校",
        "第一中学",
        "第二中学",
        "第三中学",
        "第四中学",
        "第五中学",
        "第六中学",
        "第七中学",
        "第八中学",
        "第九中学",
        "第十中学",
        "某中学",
        "各中学",
        "部分学校",
        "高等学校",
        "中学",
        "高中",
        "学校",
    }
)
_KEEP_SHANGHAI_PREFIX_STEMS = (
    "中学",
    "实验学校",
    "实验中学",
    "第一中学",
    "第二中学",
    "第三女子中学",
    "第四中学",
    "第五中学",
    "第六中学",
    "第八中学",
    "第十中学",
    "女中",
    "市一中学",
    "市二中学",
    "市三女中",
    "市四中学",
    "市八中学",
    "市十中学",
)
_PRESERVE_DISTRICT_STEM_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百\d]+|[一二三四五六七八九十]+)?(?:中学|高中|实验中学|实验学校|实验高级中学|高级中学|外国语中学|外国语学校|世外学校)$"
)
_SCHOOL_ALIASES: tuple[tuple[str, str], ...] = tuple(
    sorted(
        {
            "复旦附中青浦分校": "复旦大学附属中学青浦分校",
            "复旦大学附属中学青浦分校": "复旦大学附属中学青浦分校",
            "复旦附中浦东分校": "复旦大学附属中学浦东分校",
            "浦东复旦附中分校": "复旦大学附属中学浦东分校",
            "复旦附中分校": "复旦大学附属中学浦东分校",
            "复旦大学附属中学浦东分校": "复旦大学附属中学浦东分校",
            "上海复旦大学附属复兴中学": "复旦大学附属复兴中学",
            "复旦大学附属复兴中学": "复旦大学附属复兴中学",
            "复旦附中徐汇分校": "复旦大学附属中学徐汇分校",
            "复旦大学附属中学徐汇分校": "复旦大学附属中学徐汇分校",
            "复旦附中": "复旦大学附属中学",
            "复旦大学附中": "复旦大学附属中学",
            "复旦大学附属中学": "复旦大学附属中学",
            "交大附中嘉定分校": "上海交通大学附属中学嘉定分校",
            "上海交通大学附属中学嘉定分校": "上海交通大学附属中学嘉定分校",
            "交大附中闵行分校": "上海交通大学附属中学闵行分校",
            "上海交通大学附属中学闵行分校": "上海交通大学附属中学闵行分校",
            "交大附中浦东实验高中": "上海交通大学附属中学浦东实验高中",
            "上海交通大学附属中学浦东实验高中": "上海交通大学附属中学浦东实验高中",
            "交大附中": "上海交通大学附属中学",
            "上海交大附中": "上海交通大学附属中学",
            "交通大学附属中学": "上海交通大学附属中学",
            "上海交通大学附属中学": "上海交通大学附属中学",
            "华东师大二附中紫竹分校": "华东师范大学第二附属中学紫竹分校",
            "华师大二附中紫竹分校": "华东师范大学第二附属中学紫竹分校",
            "华二紫竹": "华东师范大学第二附属中学紫竹分校",
            "华东师范大学第二附属中学紫竹分校": "华东师范大学第二附属中学紫竹分校",
            "华师大二附中松江分校": "华东师范大学第二附属中学松江分校",
            "华二松江": "华东师范大学第二附属中学松江分校",
            "华东师范大学第二附属中学松江分校": "华东师范大学第二附属中学松江分校",
            "华师大二附中临港奉贤分校": "华东师范大学第二附属中学临港奉贤分校",
            "华东师范大学第二附属中学临港奉贤分校": "华东师范大学第二附属中学临港奉贤分校",
            "华师大二附中前滩学校": "华东师范大学第二附属中学前滩学校",
            "华东师范大学第二附属中学前滩学校": "华东师范大学第二附属中学前滩学校",
            "华东师大二附中": "华东师范大学第二附属中学",
            "华师大二附中": "华东师范大学第二附属中学",
            "华师二附中": "华东师范大学第二附属中学",
            "华东师大第二附属中学": "华东师范大学第二附属中学",
            "华东师范大学第二附属中学": "华东师范大学第二附属中学",
            "华东师大一附中": "华东师范大学第一附属中学",
            "华师大一附中": "华东师范大学第一附属中学",
            "华东师大三附中": "华东师范大学第三附属中学",
            "华师大三附中": "华东师范大学第三附属中学",
            "华师大松江实验高级中学": "华东师范大学松江实验高级中学",
            "上师大附中": "上海师范大学附属中学",
            "上海师大附中": "上海师范大学附属中学",
            "上海师范大学附属中学": "上海师范大学附属中学",
            "上师大附中闵行分校": "上海师范大学附属中学闵行分校",
            "上海师范大学附属中学闵行分校": "上海师范大学附属中学闵行分校",
            "同济一附中": "同济大学第一附属中学",
            "同济大学第一附属中学": "同济大学第一附属中学",
            "同济二附中": "同济大学第二附属中学",
            "同济大学第二附属中学": "同济大学第二附属中学",
            "上大附中": "上海大学附属中学",
            "上海大学附属中学": "上海大学附属中学",
            "上财附中": "上海财经大学附属中学",
            "上理附中": "上海理工大学附属中学",
            "上海理工大学附属中学": "上海理工大学附属中学",
            "华理附中": "华东理工大学附属中学",
            "华东理工大学附属中学": "华东理工大学附属中学",
            "上外附中": "上海外国语大学附属外国语学校",
            "上海外国语大学附属外国语学校": "上海外国语大学附属外国语学校",
            "上海市外国语大学附属浦东外国语学校": "上海外国语大学附属浦东外国语学校",
            "外国语大学附属浦东外国语学校": "上海外国语大学附属浦东外国语学校",
            "上海立信会计金融学院附属高行中学": "上海立信会计金融学院附属高行中学",
            "立信会计金融学院附属高行中学": "上海立信会计金融学院附属高行中学",
            "上海中学东校": "上海中学东校",
            "上中东校": "上海中学东校",
            "上海中学": "上海中学",
            "上海市实验学校": "上海市实验学校",
            "上海实验学校": "上海市实验学校",
            "曹杨二中": "曹杨第二中学",
            "上海市曹杨第二中学": "曹杨第二中学",
            "七宝中学浦江分校": "七宝中学浦江分校",
            "松江二中": "松江第二中学",
            "上海市松江第二中学": "松江第二中学",
            "松江一中": "上海市松江区第一中学",
            "嘉定一中": "上海市嘉定区第一中学",
            "嘉定第一中学": "上海市嘉定区第一中学",
            "嘉定二中": "上海市嘉定区第二中学",
            "嘉定第二中学": "上海市嘉定区第二中学",
            "嘉定安亭高级中学": "安亭高级中学",
            "嘉定封浜高级中学": "封浜高级中学",
            "第三女子中学": "上海市第三女子中学",
            "第三子女中": "上海市第三女子中学",
            "市三女中": "上海市第三女子中学",
            "金山中学": "金山中学",
            "上实东校": "上海市实验学校东校",
        }.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    )
)
_SCHOOL_NAME_RE = re.compile(
    r"(?P<school>"
    r"(?:上海市?)?"
    r"(?:(?:黄浦|徐汇|长宁|静安|普陀|虹口|杨浦|闵行|宝山|嘉定|浦东新|金山|松江|青浦|奉贤|崇明)区)?"
    r"(?:上海[市]?[^\s,，。；;：:（）()【】\[\]\d]{1,18}|[^\s,，。；;：:（）()【】\[\]\d]{2,22}?)"
    r"(?:附属[^\s,，。；;：:（）()【】\[\]\d]{0,14}(?:中学|高中|学校)|(?:高级|完全|初级|实验|外国语)?中学|高中|女中|实验学校|学校)"
    r"(?:(?:紫竹|青浦|浦东|徐汇|松江|嘉定|闵行|奉贤|金山|宝山|崇明|临港奉贤|临港|前滩|东|南|西|北|浦江|国际|康城)?(?:分校|校区|东校))?"
    r")"
)


def _strip_city_and_district_prefix(name: str) -> str:
    """规范化上海市与区级前缀，保留大学前缀与区属数字校名的消歧前缀。"""
    cleaned = name.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("上海市"):
        rest = cleaned[3:]
        district_match = _SHANGHAI_DISTRICT_PREFIX_RE.match(rest)
        if district_match:
            after_district = rest[district_match.end() :]
            if _PRESERVE_DISTRICT_STEM_RE.match(after_district):
                return cleaned
            cleaned = after_district
        elif rest in _KEEP_SHANGHAI_PREFIX_STEMS or rest.startswith(("市一", "市二", "市三", "市四", "市八", "市十", "实验")):
            return cleaned
        else:
            cleaned = rest
    elif cleaned.startswith("上海"):
        district_match = _SHANGHAI_DISTRICT_PREFIX_RE.match(cleaned[2:])
        if district_match:
            after_district = cleaned[2 + district_match.end() :]
            if _PRESERVE_DISTRICT_STEM_RE.match(after_district):
                return f"上海市{cleaned[2:]}"
            cleaned = after_district
    district_only = _SHANGHAI_DISTRICT_PREFIX_RE.match(cleaned)
    if district_only:
        after_district = cleaned[district_only.end() :]
        if _PRESERVE_DISTRICT_STEM_RE.match(after_district):
            return f"上海市{cleaned}"
        cleaned = after_district
    return cleaned


def infer_paper_school(title: str | None) -> str | None:
    """从试卷标题确定性提取单校规范校名；联考、全市/全区统考与噪声标题返回 None。"""
    if not title or not title.strip():
        return None
    text = title.strip()
    while True:
        updated = _LEADING_TAG_RE.sub("", text).strip()
        if updated == text:
            break
        text = updated
    while True:
        updated = _LEADING_YEAR_TERM_RE.sub("", text).strip()
        if updated == text:
            break
        text = updated
    if not text:
        return None
    stop_match = _HEAD_STOP_RE.search(text)
    head = text[: stop_match.start()].strip() if stop_match else text.strip()
    if not head:
        return None
    if _JOINT_HEAD_RE.search(head):
        return None
    normalized_head = head
    if normalized_head.startswith("上海市") and normalized_head[3:] not in _KEEP_SHANGHAI_PREFIX_STEMS:
        maybe_district = _SHANGHAI_DISTRICT_PREFIX_RE.match(normalized_head[3:])
        if not maybe_district or not _PRESERVE_DISTRICT_STEM_RE.match(normalized_head[3 + maybe_district.end() :]):
            normalized_head = normalized_head[3:]
    for alias, canonical in _SCHOOL_ALIASES:
        if alias in head or alias in normalized_head:
            return canonical
    match = _SCHOOL_NAME_RE.search(head)
    if not match:
        return None
    raw_school = match.group("school").strip()
    cleaned = _strip_city_and_district_prefix(raw_school)
    if not cleaned or len(cleaned) < 4:
        return None
    if cleaned in _GENERIC_SCHOOL_DENYLIST:
        return None
    if _JOINT_HEAD_RE.search(cleaned):
        return None
    if any(token in cleaned for token in ("普通高", "联考", "联合", "测试", "调研", "模拟", "试题", "试卷", "招生", "部分")):
        return None
    for alias, canonical in _SCHOOL_ALIASES:
        if cleaned == alias:
            return canonical
    return cleaned


def infer_paper_exam_year(title: str | None, *, info_date: str | None = None) -> int | None:
    """提取公历考试年份；区分「2025-2026学年上/下学期」与「2026届上学期」口径。"""
    text = (title or "").strip()
    if text:
        explicit = re.search(r"(?<!\d)(19\d{2}|20\d{2})\s*年(?![级份])", text)
        if explicit and not re.search(rf"{explicit.group(1)}\s*[-—–~至/]\s*(?:19|20)\d{{2}}\s*学年", text):
            year = int(explicit.group(1))
            if 1990 <= year <= 2035:
                return year

        acad = re.search(r"(?<!\d)(19\d{2}|20\d{2})\s*[-—–~至/]\s*(19\d{2}|20\d{2})\s*学年", text)
        if acad:
            start_y, end_y = int(acad.group(1)), int(acad.group(2))
            if any(token in text for token in _FALL_YEAR_HINTS) and not any(t in text for t in _SPRING_YEAR_HINTS):
                return start_y
            return end_y

        cohort = re.search(r"(?<!\d)(19\d{2}|20\d{2})\s*届", text)
        if cohort:
            grad_y = int(cohort.group(1))
            if any(token in text for token in _FALL_YEAR_HINTS) and not any(t in text for t in _SPRING_YEAR_HINTS):
                return grad_y - 1
            return grad_y

    if info_date:
        m_date = re.search(r"(?<!\d)(19\d{2}|20\d{2})[/-]\d{1,2}[/-]\d{1,2}", info_date)
        if m_date:
            year = int(m_date.group(1))
            if 1990 <= year <= 2035:
                return year

    if text:
        fallback = re.search(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)", text)
        if fallback:
            year = int(fallback.group(1))
            if 1990 <= year <= 2035:
                return year
    return None


def infer_paper_region(title: str | None, *, province: str | None = None) -> str | None:
    """推导精确到上海行政区的地区（如「上海杨浦区」），跨区联考或未指明区属保留「上海」。"""
    text = (title or "").strip()
    prov = (province or "").strip()
    if prov == "上海市":
        prov = "上海"

    if prov and prov != "上海":
        for prefix, label in _NON_SHANGHAI_PREFIXES:
            if prefix in text and label.startswith(prov):
                return label
        return prov

    if not prov:
        sh_pos = text.find("上海")
        for prefix, label in _NON_SHANGHAI_PREFIXES:
            p_pos = text.find(prefix)
            if p_pos != -1 and (sh_pos == -1 or p_pos < sh_pos):
                return label

    matched_districts: list[str] = []
    for kw, canonical in _DISTRICT_KEYWORDS:
        if kw in text and canonical not in matched_districts:
            matched_districts.append(canonical)
    if len(matched_districts) == 1:
        return matched_districts[0]
    if len(matched_districts) > 1:
        return "上海"

    for school_kw, district in _SCHOOL_DISTRICTS:
        if school_kw in text:
            return district

    if "上海" in text or prov == "上海":
        return "上海"
    return None


def infer_paper_grade(title: str | None, *, raw_grade: str | None = None) -> str | None:
    """明确的来源年级优先，缺失或无法唯一确定时沿用卷名推断。"""
    if raw_grade and raw_grade.strip():
        grades = extract_explicit_grades(raw_grade)
        if len(grades) == 1:
            return grades[0]
        logger.warning("zjw_unknown_raw_grade: 组卷网年级无法唯一映射，按卷名推断")
    text = (title or "").strip()
    for grade in ("高三", "高二", "高一"):
        if grade in text:
            return grade
    if any(k in text for k in ("一模", "二模", "三模", "高考", "普通高等学校")):
        return "高三"
    return None


def infer_paper_semester(title: str | None) -> str | None:
    """从标题提取学期（上学期/下学期）。"""
    text = (title or "").strip()
    if any(k in text for k in ("上学期", "第一学期")):
        return "上学期"
    if any(k in text for k in ("下学期", "第二学期")):
        return "下学期"
    return None


def infer_paper_exam_type(title: str | None, *, raw_exam_type: str | None = None) -> str | None:
    """来源类型精确映射；未知原值仅存原始列，按卷名兜底。"""
    raw = (raw_exam_type or "").strip()
    if raw:
        if raw in ZJW_EXAM_TYPE_MAP:
            return ZJW_EXAM_TYPE_MAP[raw]
        logger.warning("zjw_unknown_raw_exam_type: 组卷网考试类型未映射，按卷名推断")
    text = (title or "").strip()
    for canonical, keywords in (
        ("高考真题", ("高考真题", "全国普通高等学校", "普通高等学校招生", "春季高考")),
        ("三模", ("三模", "第三次模拟", "第三次调研", "第三次质量")),
        ("二模", ("二模", "第二次模拟", "第二次调研", "第二次学习能力诊断", "第二次质量", "学业质量调研（二）")),
        ("一模", ("一模", "第一次模拟", "第一次调研", "第一次学习能力诊断", "学习能力诊断卷", "一轮质检", "模拟质量调研")),
        ("二轮复习", ("二轮复习", "复习讲义")),
        ("一轮复习", ("一轮复习", "【讲】", "【练】")),
        ("专题练习", ("专题练习", "知识必备一遍通", "课时冲关")),
        ("学业水平考试", ("学业水平", "合格考")),
        ("强基计划", ("强基",)),
        ("期末", ("期末", "期终", "学期末")),
        ("期中", ("期中",)),
        ("开学考试", ("开学", "期初", "摸底", "初态", "寒假作业检查")),
        ("阶段检测", ("阶段检测", "阶段测试", "阶段练习", "阶段性", "月考", "学情调研", "质量监控", "周练", "单元")),
        ("模拟预测", ("模拟预测", "模拟", "热身")),
    ):
        if any(k in text for k in keywords):
            return canonical
    return None


def resolve_school_search_terms(school: str | None) -> tuple[str, ...]:
    """将学校筛选关键词展开为本身及规范别名，便于简称检索规范校名。"""
    normalized = (school or "").strip()
    if not normalized:
        return ()
    terms: list[str] = [normalized]
    for alias, canonical in _SCHOOL_ALIASES:
        if normalized == alias and canonical not in terms:
            terms.append(canonical)
        elif normalized == canonical and alias not in terms:
            terms.append(alias)
    return tuple(terms)


def infer_paper_metadata(
    title: str | None,
    *,
    province: str | None = None,
    raw_grade: str | None = None,
    raw_exam_type: str | None = None,
    info_date: str | None = None,
) -> PaperMetadataInference:
    """一次推导试卷的年份、精确地区、学校、年级、学期与考试类型。"""
    return PaperMetadataInference(
        exam_year=infer_paper_exam_year(title, info_date=info_date),
        region=infer_paper_region(title, province=province),
        school=infer_paper_school(title),
        grade=infer_paper_grade(title, raw_grade=raw_grade),
        semester=infer_paper_semester(title),
        exam_type=infer_paper_exam_type(title, raw_exam_type=raw_exam_type),
    )


def apply_inferred_paper_metadata(
    paper,
    inferred: PaperMetadataInference,
    *,
    overwrite_coarse_region: bool = True,
) -> bool:
    """只补全缺失值（及将粗粒度「上海」细化为具体区），不覆盖已有人工精确值。"""
    changed = False
    if paper.exam_year is None and inferred.exam_year is not None:
        paper.exam_year = inferred.exam_year
        changed = True
    if inferred.region is not None:
        should_set_region = (
            not paper.region
            or (overwrite_coarse_region and paper.region == "上海" and inferred.region.startswith("上海") and len(inferred.region) > 2)
        )
        if should_set_region and paper.region != inferred.region:
            paper.region = inferred.region
            changed = True
    if not getattr(paper, "school", None) and inferred.school:
        paper.school = inferred.school
        changed = True
    if not paper.grade and inferred.grade:
        paper.grade = inferred.grade
        changed = True
    if not paper.semester and inferred.semester:
        paper.semester = inferred.semester
        changed = True
    if not paper.exam_type and inferred.exam_type:
        paper.exam_type = inferred.exam_type
        changed = True
    return changed

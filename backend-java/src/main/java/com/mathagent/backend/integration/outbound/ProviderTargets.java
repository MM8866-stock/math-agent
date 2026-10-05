/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/outbound/ProviderTargets.java）。
 */
package com.mathagent.backend.integration.outbound;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * 模型提供方出站目标的纯语法与地址准入校验，对照 Python {@code app/clients/provider_targets.py}。
 *
 * <p>这是 SSRF 守卫的判据所在，因此**保留网段表照抄 Python 的 {@code ipaddress} 内部表**， 不按「看起来像内网」自行归纳：{@code
 * 172.32.0.1} 在 172.16/12 之外应当放行，{@code 3fff::1} 落在 Python 的文档段里应当拒绝。取值全部由 `provider-targets.json`
 * 的黄金向量固定。
 *
 * <p>本类只做纯逻辑；实际出站还要把 DNS 的**每一个**答案地址都过一遍 {@link #publicAddress}。
 */
public final class ProviderTargets {
  /** IPv4 保留段，取自 Python {@code IPv4Address._constants._private_networks}。 */
  private static final List<Cidr> V4_PRIVATE =
      cidrs(
          "0.0.0.0/8",
          "10.0.0.0/8",
          "127.0.0.0/8",
          "169.254.0.0/16",
          "172.16.0.0/12",
          "192.0.0.0/24",
          "192.0.0.170/31",
          "192.0.2.0/24",
          "192.168.0.0/16",
          "198.18.0.0/15",
          "198.51.100.0/24",
          "203.0.113.0/24",
          "240.0.0.0/4",
          "255.255.255.255/32");

  /** 上述保留段里的例外：落在保留段内但仍算公网。 */
  private static final List<Cidr> V4_EXCEPTIONS = cidrs("192.0.0.9/32", "192.0.0.10/32");

  /** 运营商级 NAT：Python 的 {@code is_global} 对它单独判假。 */
  private static final Cidr V4_CGNAT = cidrs("100.64.0.0/10").get(0);

  /** IPv6 保留段，取自 Python {@code IPv6Address._constants._private_networks}。 */
  private static final List<Cidr> V6_PRIVATE =
      cidrs(
          "::1/128",
          "::/128",
          "::ffff:0.0.0.0/96",
          "64:ff9b:1::/48",
          "100::/64",
          "2001::/23",
          "2001:db8::/32",
          "2002::/16",
          "3fff::/20",
          "fc00::/7",
          "fe80::/10");

  /** 上述保留段里的例外。 */
  private static final List<Cidr> V6_EXCEPTIONS =
      cidrs(
          "2001:1::1/128",
          "2001:1::2/128",
          "2001:3::/32",
          "2001:4:112::/48",
          "2001:20::/28",
          "2001:30::/28");

  /** 地址转换机制：解析阶段直接拒绝，避免用映射后的地址绕过准入。 */
  /** 操作到固定 API 路径的映射，与 Python {@code OPERATION_PATHS} 逐值一致。 */
  private static final java.util.Map<String, String> OPERATION_PATHS =
      java.util.Map.of(
          "models", "/models", "embedding", "/embeddings", "chat", "/chat/completions");

  /** 部署目标 id 的形状：小写字母数字开头，后接 0–63 个小写字母数字、下划线或连字符。 */
  private static final java.util.regex.Pattern TARGET_ID =
      java.util.regex.Pattern.compile("[a-z0-9][a-z0-9_-]{0,63}");

  private static final List<Cidr> V6_TRANSITIONS =
      cidrs("2002::/16", "2001::/32", "64:ff9b::/96", "64:ff9b:1::/48");

  private ProviderTargets() {}

  /** 目标不合法：与 Python 的 {@code _reject_target} 同码同消息，由调用方翻成 400。 */
  public static final class Rejected extends RuntimeException {
    /** 统一消息，不带输入值，避免把配置内容带进错误体。 */
    public Rejected() {
      super("Model provider target is not allowed");
    }
  }

  /**
   * 校验并规范化主机名：去尾点转小写，IP 返回压缩形式，DNS 名逐标签校验。
   *
   * <p>返回 IP 字面量时用压缩形式，因此 {@code ::1} 与 {@code 0:0:0:0:0:0:0:1} 归一成同一个串。
   */
  public static String normalizeHostname(String value) {
    if (value == null || value.isEmpty() || hasControlOrSpace(value)) throw new Rejected();
    String hostname = stripTrailingDots(value).toLowerCase(Locale.ROOT);
    byte[] literal = parseLiteral(hostname);
    if (literal != null) return canonical(unwrapIpv4Mapped(literal));
    if (hostname.length() > 253) throw new Rejected();
    for (String label : hostname.split("\\.", -1)) {
      if (!isHostLabel(label)) throw new Rejected();
    }
    return hostname;
  }

  /**
   * 校验并规范化基础路径：须以 / 开头、不含转义字符与 {@code .} / {@code ..} 段，末尾斜杠去掉。
   *
   * <p>空串合法（表示根路径）。
   */
  public static String normalizeBasePath(String value) {
    if (value == null) throw new Rejected();
    if (!value.isEmpty()) {
      if (!value.startsWith("/")) throw new Rejected();
      for (char c : value.toCharArray()) {
        if (c == '%' || c == '\\' || c == '?' || c == '#' || isControlOrSpace(c))
          throw new Rejected();
      }
      if (value.contains("//")) throw new Rejected();
      for (String segment : value.split("/", -1)) {
        if (segment.equals(".") || segment.equals("..")) throw new Rejected();
      }
    }
    return stripTrailingSlashes(value);
  }

  /**
   * 校验并规范化公网提供方地址：只允许 HTTPS 443、无凭据、主机名合法、路径合法。
   *
   * <p>这里只做语法校验；真正的出站准入还要把 DNS 的每个答案交给 {@link #publicAddress}。
   */
  public static String normalizePublicUrl(String value) {
    if (value == null || value.isEmpty()) throw new Rejected();
    for (char c : value.toCharArray()) {
      if (c == '%' || c == '\\' || c == '?' || c == '#' || isControlOrSpace(c))
        throw new Rejected();
    }
    Parsed parsed = parseUrl(value);
    if (parsed == null) throw new Rejected();
    if (!"https".equals(parsed.scheme()) || parsed.host() == null || parsed.hasCredentials()) {
      throw new Rejected();
    }
    if (parsed.port() != null && parsed.port() != 443) throw new Rejected();
    String hostname = normalizeHostname(parsed.host());
    if (hostname.equals("localhost") || hostname.endsWith(".localhost")) throw new Rejected();
    byte[] literal = parseLiteral(hostname);
    if (literal != null) publicAddress(hostname);
    String authority = hostname.contains(":") ? "[" + hostname + "]" : hostname;
    return "https://" + authority + normalizeBasePath(parsed.path());
  }

  /**
   * 把地址字面量校验并归一成压缩形式；不是公网地址就抛 {@link Rejected}。
   *
   * <p>拒绝条件与 Python 的 {@code _public_address} 一致：非全局，或落在私网/回环/链路本地/ 组播/保留/未指定任一类里。
   */
  public static String publicAddress(String value) {
    byte[] parsed = parseLiteral(value);
    if (parsed == null) throw new Rejected();
    byte[] bytes = unwrapIpv4Mapped(parsed);
    if (isMulticast(bytes) || isLoopback(bytes) || isLinkLocal(bytes) || isUnspecified(bytes)) {
      throw new Rejected();
    }
    List<Cidr> privates = bytes.length == 4 ? V4_PRIVATE : V6_PRIVATE;
    List<Cidr> exceptions = bytes.length == 4 ? V4_EXCEPTIONS : V6_EXCEPTIONS;
    if (within(bytes, privates) && !within(bytes, exceptions)) throw new Rejected();
    if (bytes.length == 4 && V4_CGNAT.contains(bytes)) throw new Rejected();
    // 转换机制在 Python 里于解析阶段就拒；放行它们等于让映射后的地址绕过准入。
    if (bytes.length == 16 && within(bytes, V6_TRANSITIONS)) throw new Rejected();
    return canonical(bytes);
  }

  /**
   * v4-mapped IPv6（{@code ::ffff:a.b.c.d}）拆回 IPv4 再判定。
   *
   * <p>与 Python 的 {@code ipv4_mapped} 一致：不拆就等于给了一条绕过 IPv4 准入的路径 —— {@code ::ffff:10.0.0.1} 会以「IPv6
   * 公网地址」的身份混过去。
   */
  private static byte[] unwrapIpv4Mapped(byte[] bytes) {
    if (bytes.length != 16) return bytes;
    for (int index = 0; index < 10; index++) if (bytes[index] != 0) return bytes;
    if ((bytes[10] & 0xFF) != 0xFF || (bytes[11] & 0xFF) != 0xFF) return bytes;
    return new byte[] {bytes[12], bytes[13], bytes[14], bytes[15]};
  }

  /**
   * 按操作类型取固定的 API 路径；显式传入的 {@code apiPath} 与操作不符时拒绝。
   *
   * <p>路径不能由调用方自由指定：操作与路径一一对应，允许自由指定等于允许把请求打到任意端点。
   */
  public static String validateOperationPath(String operation, String apiPath) {
    String expected = OPERATION_PATHS.get(operation);
    if (expected == null || (apiPath != null && !apiPath.equals(expected))) throw new Rejected();
    return expected;
  }

  /** 把部署目标 id 转成 {@code target://} 引用；id 形状不合法时拒绝。 */
  public static String targetReference(String targetId) {
    if (targetId == null || !TARGET_ID.matcher(targetId).matches()) throw new Rejected();
    return "target://" + targetId;
  }

  /** 从 {@code target://} 引用解出目标 id；不是该形式返回 null。 */
  public static String referenceTargetId(String reference) {
    if (reference == null || !reference.startsWith("target://")) return null;
    String targetId = reference.substring("target://".length());
    if (!TARGET_ID.matcher(targetId).matches()) throw new Rejected();
    return targetId;
  }

  /**
   * 校验凭据与鉴权模式匹配，且不含控制字符。
   *
   * <p>只覆盖公开路径：非部署目标引用一律要求非空凭据。**部署目标（{@code target://}）未移植** —— 它不在模型提供方路由的可达面上（api_url 必须过 {@link
   * #normalizePublicUrl}）， 因此这里对 {@code target://} 引用显式拒绝，而不是静默按公开路径放行。
   */
  public static void validateCredential(String reference, String credential) {
    if (credential == null) throw new Rejected();
    if (referenceTargetId(reference) != null) throw new Rejected();
    if (credential.strip().isEmpty()) throw new Rejected();
    for (char c : credential.toCharArray()) {
      if (c < 32 || c == 127) throw new Rejected();
    }
  }

  /** 解析 IP 字面量；不是字面量（含域名）返回 null，绝不触发 DNS。 */
  static byte[] parseLiteral(String value) {
    if (value == null || value.isEmpty()) return null;
    return value.indexOf(':') >= 0 ? parseIpv6(value) : parseIpv4(value);
  }

  /** 严格 IPv4：四段十进制、每段 1–3 位、无前导零、值 ≤255（与 Python 的 ipaddress 一致）。 */
  private static byte[] parseIpv4(String value) {
    String[] parts = value.split("\\.", -1);
    if (parts.length != 4) return null;
    byte[] out = new byte[4];
    for (int index = 0; index < 4; index++) {
      String part = parts[index];
      if (part.isEmpty() || part.length() > 3) return null;
      if (part.length() > 1 && part.charAt(0) == '0') return null;
      int number = 0;
      for (char c : part.toCharArray()) {
        if (c < '0' || c > '9') return null;
        number = number * 10 + (c - '0');
      }
      if (number > 255) return null;
      out[index] = (byte) number;
    }
    return out;
  }

  /**
   * IPv6 文本解析，支持 {@code ::} 压缩与末尾 IPv4 形式；非法返回 null。
   *
   * <p>先按 {@code ::} 切成前后两段各自收集 16 位组，再按缺省组数补零 —— 不能把两段接成一个 列表再回头找插入点，那样 {@code
   * 2606:4700:4700::1111} 会被写成 {@code 2606:4700:4700:1111::}。
   */
  private static byte[] parseIpv6(String value) {
    if (value.isEmpty() || value.contains("%")) return null;
    String text = value;
    int lastColon = value.lastIndexOf(':');
    if (lastColon >= 0 && value.indexOf('.', lastColon) > lastColon) {
      // 末尾 IPv4 形式：折算成两个十六进制组再走同一条解析路径。
      byte[] v4 = parseIpv4(value.substring(lastColon + 1));
      if (v4 == null) return null;
      int high = ((v4[0] & 0xFF) << 8) | (v4[1] & 0xFF);
      int low = ((v4[2] & 0xFF) << 8) | (v4[3] & 0xFF);
      text =
          value.substring(0, lastColon + 1)
              + Integer.toHexString(high)
              + ":"
              + Integer.toHexString(low);
    }
    int gap = text.indexOf("::");
    if (gap != text.lastIndexOf("::")) return null;
    List<Integer> head = new ArrayList<>();
    List<Integer> tail = new ArrayList<>();
    if (gap >= 0) {
      if (!collectGroups(text.substring(0, gap), head)) return null;
      if (!collectGroups(text.substring(gap + 2), tail)) return null;
      if (head.size() + tail.size() > 7) return null;
    } else {
      if (!collectGroups(text, head)) return null;
      if (head.size() != 8) return null;
    }
    int[] groups = new int[8];
    for (int index = 0; index < head.size(); index++) groups[index] = head.get(index);
    for (int index = 0; index < tail.size(); index++) {
      groups[8 - tail.size() + index] = tail.get(index);
    }
    byte[] out = new byte[16];
    for (int index = 0; index < 8; index++) {
      out[index * 2] = (byte) (groups[index] >> 8);
      out[index * 2 + 1] = (byte) groups[index];
    }
    return out;
  }

  /** 把一段冒号分隔的 16 位组收进列表；空段非法（{@code ::} 已在上层切走）。 */
  private static boolean collectGroups(String part, List<Integer> out) {
    if (part.isEmpty()) return true;
    for (String piece : part.split(":", -1)) {
      if (piece.isEmpty() || piece.length() > 4) return false;
      int number = 0;
      for (char c : piece.toCharArray()) {
        int digit = Character.digit(c, 16);
        if (digit < 0) return false;
        number = number * 16 + digit;
      }
      out.add(number);
    }
    return true;
  }

  /** RFC 5952 压缩形式：小写、去前导零、最长零段压成 {@code ::}（与 Python 的 compressed 一致）。 */
  static String canonical(byte[] bytes) {
    if (bytes.length == 4) {
      return (bytes[0] & 0xFF)
          + "."
          + (bytes[1] & 0xFF)
          + "."
          + (bytes[2] & 0xFF)
          + "."
          + (bytes[3] & 0xFF);
    }
    int[] groups = new int[8];
    for (int index = 0; index < 8; index++) {
      groups[index] = ((bytes[index * 2] & 0xFF) << 8) | (bytes[index * 2 + 1] & 0xFF);
    }
    int bestStart = -1;
    int bestLength = 0;
    for (int index = 0; index < 8; index++) {
      if (groups[index] != 0) continue;
      int run = 0;
      while (index + run < 8 && groups[index + run] == 0) run++;
      if (run > bestLength) {
        bestStart = index;
        bestLength = run;
      }
      index += run - 1;
    }
    if (bestLength < 2) bestStart = -1;
    StringBuilder out = new StringBuilder();
    for (int index = 0; index < 8; index++) {
      if (index == bestStart) {
        out.append("::");
        index += bestLength - 1;
        continue;
      }
      if (out.length() > 0 && out.charAt(out.length() - 1) != ':') out.append(':');
      out.append(Integer.toHexString(groups[index]));
    }
    return out.toString();
  }

  /** 组播：IPv4 224/4、IPv6 ff00::/8。 */
  private static boolean isMulticast(byte[] bytes) {
    return bytes.length == 4 ? (bytes[0] & 0xF0) == 0xE0 : (bytes[0] & 0xFF) == 0xFF;
  }

  /** 回环：IPv4 127/8、IPv6 ::1。 */
  private static boolean isLoopback(byte[] bytes) {
    if (bytes.length == 4) return (bytes[0] & 0xFF) == 127;
    for (int index = 0; index < 15; index++) if (bytes[index] != 0) return false;
    return bytes[15] == 1;
  }

  /** 链路本地：IPv4 169.254/16、IPv6 fe80::/10。 */
  private static boolean isLinkLocal(byte[] bytes) {
    if (bytes.length == 4) return (bytes[0] & 0xFF) == 169 && (bytes[1] & 0xFF) == 254;
    return (bytes[0] & 0xFF) == 0xFE && (bytes[1] & 0xC0) == 0x80;
  }

  /** 未指定地址：IPv4 0.0.0.0、IPv6 ::。 */
  private static boolean isUnspecified(byte[] bytes) {
    for (byte value : bytes) if (value != 0) return false;
    return true;
  }

  private static boolean within(byte[] bytes, List<Cidr> networks) {
    for (Cidr network : networks) if (network.contains(bytes)) return true;
    return false;
  }

  /** 极简 CIDR：只支持前缀按位比较，够用且不引入额外解析。 */
  private static final class Cidr {
    private final byte[] network;
    private final int prefix;

    Cidr(byte[] network, int prefix) {
      this.network = network;
      this.prefix = prefix;
    }

    boolean contains(byte[] address) {
      if (address.length != network.length) return false;
      int full = prefix / 8;
      for (int index = 0; index < full; index++) {
        if (address[index] != network[index]) return false;
      }
      int rest = prefix % 8;
      if (rest == 0) return true;
      int mask = 0xFF << (8 - rest);
      return (address[full] & mask) == (network[full] & mask);
    }
  }

  /** 解析一组 CIDR 字面量；启动期常量，格式错误即抛，不留静默降级。 */
  private static List<Cidr> cidrs(String... values) {
    List<Cidr> out = new ArrayList<>();
    for (String value : values) {
      int slash = value.indexOf('/');
      byte[] network = parseLiteral(value.substring(0, slash));
      if (network == null) throw new IllegalStateException("bad network literal: " + value);
      out.add(new Cidr(network, Integer.parseInt(value.substring(slash + 1))));
    }
    return List.copyOf(out);
  }

  /** 主机名标签：字母数字开头结尾，中间可带连字符。 */
  private static boolean isHostLabel(String label) {
    if (label.isEmpty() || label.length() > 63) return false;
    for (int index = 0; index < label.length(); index++) {
      char c = label.charAt(index);
      boolean alnum = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
      if (!alnum && c != '-') return false;
      if (c == '-' && (index == 0 || index == label.length() - 1)) return false;
    }
    return true;
  }

  private static boolean hasControlOrSpace(String value) {
    for (char c : value.toCharArray()) if (isControlOrSpace(c)) return true;
    return false;
  }

  private static boolean isControlOrSpace(char c) {
    return c <= 32 || c == 127;
  }

  private static String stripTrailingDots(String value) {
    int end = value.length();
    while (end > 0 && value.charAt(end - 1) == '.') end--;
    return value.substring(0, end);
  }

  private static String stripTrailingSlashes(String value) {
    int end = value.length();
    while (end > 0 && value.charAt(end - 1) == '/') end--;
    return value.substring(0, end);
  }

  /** URL 的极简解析结果；只取本校验需要的四项。 */
  private record Parsed(
      String scheme, String host, Integer port, boolean hasCredentials, String path) {}

  /**
   * 解析 {@code scheme://[user[:pw]@]host[:port][/path]}。
   *
   * <p>刻意不引 URL 解析器：Java 的 {@code URI} 对非法主机名会抛不同异常，且会把 {@code %2F} 之类解码，与 Python 的 {@code
   * urlsplit} 语义对不齐。这里只按固定结构切分。
   */
  private static Parsed parseUrl(String value) {
    int schemeEnd = value.indexOf("://");
    if (schemeEnd <= 0) return null;
    String scheme = value.substring(0, schemeEnd);
    String rest = value.substring(schemeEnd + 3);
    int pathStart = rest.indexOf('/');
    String authority = pathStart < 0 ? rest : rest.substring(0, pathStart);
    String path = pathStart < 0 ? "" : rest.substring(pathStart);
    if (authority.isEmpty()) return null;
    boolean credentials = false;
    int at = authority.lastIndexOf('@');
    if (at >= 0) {
      credentials = true;
      authority = authority.substring(at + 1);
    }
    String host = authority;
    Integer port = null;
    if (authority.startsWith("[")) {
      int close = authority.indexOf(']');
      if (close < 0) return null;
      host = authority.substring(1, close);
      String remainder = authority.substring(close + 1);
      if (!remainder.isEmpty()) {
        if (!remainder.startsWith(":")) return null;
        port = parsePort(remainder.substring(1));
        if (port == null) return null;
      }
    } else {
      int colon = authority.indexOf(':');
      if (colon >= 0) {
        host = authority.substring(0, colon);
        port = parsePort(authority.substring(colon + 1));
        if (port == null) return null;
      }
    }
    if (host.isEmpty()) return null;
    return new Parsed(scheme, host, port, credentials, path);
  }

  /** 端口必须是纯数字；空串按缺失处理。 */
  private static Integer parsePort(String value) {
    if (value.isEmpty()) return null;
    int port = 0;
    for (char c : value.toCharArray()) {
      if (c < '0' || c > '9') return null;
      port = port * 10 + (c - '0');
      if (port > 65535) return null;
    }
    return port;
  }
}

// just enough of the mql5 api to run the EA on linux
#pragma once
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <unistd.h>
#include <vector>

typedef std::string string;
#define ulong unsigned long long

enum { INVALID_HANDLE = -1, INIT_SUCCEEDED = 0, INIT_PARAMETERS_INCORRECT = 1 };
enum { FILE_READ = 1, FILE_WRITE = 2, FILE_TXT = 4, FILE_ANSI = 8, FILE_REWRITE = 16 };
enum { WHOLE_ARRAY = -1, CP_UTF8 = 65001 };
enum { TERMINAL_CONNECTED, TERMINAL_TRADE_ALLOWED, MQL_TRADE_ALLOWED };
enum { ACCOUNT_TRADE_ALLOWED, ACCOUNT_TRADE_EXPERT, ACCOUNT_MARGIN_MODE };
enum { ACCOUNT_MARGIN_MODE_RETAIL_NETTING = 0, ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 2 };
enum { ACCOUNT_EQUITY, ACCOUNT_BALANCE, ACCOUNT_MARGIN_FREE, ACCOUNT_MARGIN, ACCOUNT_CURRENCY };
enum { SYMBOL_BID, SYMBOL_ASK, SYMBOL_TRADE_TICK_VALUE_LOSS, SYMBOL_TRADE_TICK_VALUE, SYMBOL_POINT,
       SYMBOL_TRADE_TICK_SIZE, SYMBOL_VOLUME_MIN, SYMBOL_VOLUME_STEP, SYMBOL_VOLUME_MAX };
enum { SYMBOL_TRADE_STOPS_LEVEL, SYMBOL_DIGITS, SYMBOL_FILLING_MODE };
enum { SYMBOL_FILLING_FOK = 1, SYMBOL_FILLING_IOC = 2 };
enum ENUM_ORDER_TYPE_FILLING { ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN };
enum { ORDER_TYPE_BUY, ORDER_TYPE_SELL };
enum { POSITION_TYPE_BUY, POSITION_TYPE_SELL };
enum { POSITION_MAGIC, POSITION_TYPE, POSITION_COMMENT, POSITION_SYMBOL, POSITION_PRICE_OPEN,
       POSITION_VOLUME, POSITION_SL, POSITION_TP };
enum { DEAL_COMMENT, DEAL_ENTRY, DEAL_POSITION_ID, DEAL_PRICE, DEAL_VOLUME, DEAL_MAGIC, DEAL_SYMBOL,
       DEAL_PROFIT, DEAL_COMMISSION, DEAL_SWAP, DEAL_TIME };
enum { DEAL_ENTRY_IN, DEAL_ENTRY_OUT };
enum { TRADE_ACTION_DEAL, TRADE_ACTION_SLTP };
enum { TRADE_RETCODE_PLACED = 10008, TRADE_RETCODE_DONE = 10009, TRADE_RETCODE_DONE_PARTIAL = 10010,
       TRADE_RETCODE_TIMEOUT = 10012, TRADE_RETCODE_INVALID_STOPS = 10016, TRADE_RETCODE_NO_CHANGES = 10025,
       TRADE_RETCODE_CONNECTION = 10031 };

struct MqlTradeRequest {
  int action = 0; std::string symbol; double volume = 0; int type = 0; double price = 0, sl = 0, tp = 0;
  int deviation = 0; long magic = 0; std::string comment; ENUM_ORDER_TYPE_FILLING type_filling{};
  ulong position = 0;
};
struct MqlTradeResult { unsigned retcode = 0; ulong order = 0, deal = 0; double price = 0, volume = 0; std::string comment; };
template <class T> void ZeroMemory(T &value) { value = T{}; }

struct Pos { ulong ticket; int type; double volume, open, sl, tp; long magic; std::string comment; };
struct Deal { ulong id, position; int entry; double price, volume, profit; long magic; std::string comment; };
struct Broker {
  std::string dir, symbol = "XAUUSD";
  double bid = 2649.9, spread = 0.2, balance = 10000;
  bool connected = true, hedging = true, algoAllowed = true;
  std::vector<Pos> positions; std::vector<Deal> deals;
  ulong next = 1000; int opened = 0;
  std::string fault;
  double ask() const { return bid + spread; }
  double pnl(const Pos &p) const {
    return (p.type == POSITION_TYPE_BUY ? bid - p.open : p.open - ask()) / 0.01 * 1.0 * p.volume;
  }
  double equity() const { double e = balance; for (auto &p : positions) e += pnl(p); return e; }
  double margin() const { double m = 0; for (auto &p : positions) m += p.volume * 13250; return m; }
  void save() const {
    std::ofstream o(dir + "/broker.state");
    o.precision(17);
    o << bid << " " << balance << " " << next << " " << opened << "\n" << positions.size() << "\n";
    for (auto &p : positions) o << p.ticket << " " << p.type << " " << p.volume << " " << p.open << " "
      << p.sl << " " << p.tp << " " << p.magic << " " << (p.comment.empty() ? "-" : p.comment) << "\n";
    o << deals.size() << "\n";
    for (auto &d : deals) o << d.id << " " << d.position << " " << d.entry << " " << d.price << " "
      << d.volume << " " << d.profit << " " << d.magic << " " << (d.comment.empty() ? "-" : d.comment) << "\n";
  }
  void load() {
    std::ifstream in(dir + "/broker.state");
    if (!in) return;
    size_t n;
    in >> bid >> balance >> next >> opened >> n;
    positions.assign(n, Pos{});
    for (auto &p : positions) { in >> p.ticket >> p.type >> p.volume >> p.open >> p.sl >> p.tp >> p.magic >> p.comment; if (p.comment == "-") p.comment = ""; }
    in >> n;
    deals.assign(n, Deal{});
    for (auto &d : deals) { in >> d.id >> d.position >> d.entry >> d.price >> d.volume >> d.profit >> d.magic >> d.comment; if (d.comment == "-") d.comment = ""; }
  }
  void close(ulong ticket) {
    for (size_t i = 0; i < positions.size(); i++)
      if (positions[i].ticket == ticket) {
        Pos p = positions[i];
        double profit = pnl(p);
        balance += profit;
        deals.push_back({++next, p.ticket, DEAL_ENTRY_OUT, bid, p.volume, profit, p.magic, ""});
        positions.erase(positions.begin() + i);
        return;
      }
  }
  void move(double price) {
    bid = price;
    for (size_t i = positions.size(); i-- > 0;) {
      Pos p = positions[i];
      int way = p.type == POSITION_TYPE_BUY ? 1 : -1;
      double out = way == 1 ? bid : ask();
      if ((p.sl > 0 && (out - p.sl) * way <= 0) || (p.tp > 0 && (out - p.tp) * way >= 0)) close(p.ticket);
    }
    save();
  }
};
inline Broker broker;
inline long long clockOffsetMs = 0;
inline const Pos *selected = nullptr;

inline long long TerminalInfoInteger(int what) { return what == TERMINAL_CONNECTED ? broker.connected : 1; }
inline long long MQLInfoInteger(int) { return broker.algoAllowed; }
inline long long AccountInfoInteger(int what) {
  if (what == ACCOUNT_MARGIN_MODE) return broker.hedging ? ACCOUNT_MARGIN_MODE_RETAIL_HEDGING : ACCOUNT_MARGIN_MODE_RETAIL_NETTING;
  return 1;
}
inline double AccountInfoDouble(int what) {
  if (what == ACCOUNT_EQUITY) return broker.equity();
  if (what == ACCOUNT_BALANCE) return broker.balance;
  if (what == ACCOUNT_MARGIN) return broker.margin();
  return broker.equity() - broker.margin();
}
inline string AccountInfoString(int) { return "USD"; }
inline bool SymbolSelect(const string &s, bool) { return s == broker.symbol; }
inline double SymbolInfoDouble(const string &, int what) {
  switch (what) {
    case SYMBOL_BID: return broker.bid;
    case SYMBOL_ASK: return broker.ask();
    case SYMBOL_TRADE_TICK_VALUE_LOSS: case SYMBOL_TRADE_TICK_VALUE: return 1.0;
    case SYMBOL_POINT: case SYMBOL_TRADE_TICK_SIZE: case SYMBOL_VOLUME_MIN: case SYMBOL_VOLUME_STEP: return 0.01;
    default: return 50.0;
  }
}
inline long long SymbolInfoInteger(const string &, int what) {
  return what == SYMBOL_DIGITS ? 2 : what == SYMBOL_FILLING_MODE ? SYMBOL_FILLING_IOC : 0;
}
inline bool OrderCalcMargin(int, const string &, double volume, double, double &margin) { margin = volume * 13250; return true; }

inline int PositionsTotal() { return (int)broker.positions.size(); }
inline ulong PositionGetTicket(int i) {
  if (i < 0 || i >= PositionsTotal()) return 0;
  selected = &broker.positions[i];
  return selected->ticket;
}
inline bool PositionSelectByTicket(ulong ticket) {
  for (auto &p : broker.positions) if (p.ticket == ticket) { selected = &p; return true; }
  return false;
}
inline long long PositionGetInteger(int what) { return what == POSITION_MAGIC ? selected->magic : selected->type; }
inline string PositionGetString(int what) { return what == POSITION_COMMENT ? selected->comment : broker.symbol; }
inline double PositionGetDouble(int what) {
  return what == POSITION_PRICE_OPEN ? selected->open : what == POSITION_VOLUME ? selected->volume
       : what == POSITION_SL ? selected->sl : selected->tp;
}
inline bool HistorySelect(long long, long long) { return true; }
inline int HistoryDealsTotal() { return (int)broker.deals.size(); }
inline ulong HistoryDealGetTicket(int i) { return broker.deals[i].id; }
inline const Deal *findDeal(ulong id) { for (auto &d : broker.deals) if (d.id == id) return &d; return nullptr; }
inline bool HistoryDealSelect(ulong id) { return findDeal(id) != nullptr; }
inline long long HistoryDealGetInteger(ulong id, int what) {
  const Deal *d = findDeal(id);
  return what == DEAL_ENTRY ? d->entry : what == DEAL_POSITION_ID ? (long long)d->position
       : what == DEAL_MAGIC ? d->magic : (long long)std::time(nullptr);
}
inline string HistoryDealGetString(ulong id, int what) { return what == DEAL_COMMENT ? findDeal(id)->comment : broker.symbol; }
inline double HistoryDealGetDouble(ulong id, int what) {
  const Deal *d = findDeal(id);
  return what == DEAL_PRICE ? d->price : what == DEAL_VOLUME ? d->volume : what == DEAL_PROFIT ? d->profit : 0.0;
}

inline bool OrderSend(const MqlTradeRequest &q, MqlTradeResult &r) {
  string fault = broker.fault;
  broker.fault = "";
  if (fault == "crash_before_send") _exit(99);
  if (fault == "reject") { r.retcode = TRADE_RETCODE_INVALID_STOPS; r.comment = "invalid|stops\nrejected"; return false; }
  if (fault == "timeout_nofill") { r.retcode = TRADE_RETCODE_TIMEOUT; return false; }
  if (!broker.connected) { r.retcode = TRADE_RETCODE_CONNECTION; return false; }
  if (q.action == TRADE_ACTION_SLTP) {
    for (auto &p : broker.positions) if (p.ticket == q.position) {
      p.sl = q.sl; p.tp = q.tp; broker.save(); r.retcode = TRADE_RETCODE_DONE; return true; }
    r.retcode = TRADE_RETCODE_INVALID_STOPS; return false;
  }
  if (q.position) { broker.close(q.position); broker.save(); r.retcode = TRADE_RETCODE_DONE; return true; }
  double price = q.type == ORDER_TYPE_BUY ? broker.ask() : broker.bid;
  ulong ticket = ++broker.next;
  broker.positions.push_back({ticket, q.type == ORDER_TYPE_BUY ? POSITION_TYPE_BUY : POSITION_TYPE_SELL,
                              q.volume, price, q.sl, q.tp, q.magic, q.comment});
  ulong deal = ++broker.next;
  broker.deals.push_back({deal, ticket, DEAL_ENTRY_IN, price, q.volume, 0, q.magic, q.comment});
  broker.opened++;
  broker.save();
  if (fault == "crash_after_send") _exit(99);
  if (fault == "timeout_fill") { r.retcode = TRADE_RETCODE_TIMEOUT; return false; }
  r.retcode = TRADE_RETCODE_DONE; r.order = ticket; r.deal = deal; r.price = price; r.volume = q.volume;
  return true;
}

template <class T> int ArraySize(const std::vector<T> &v) { return (int)v.size(); }
template <class T> void ArrayResize(std::vector<T> &v, int n) { v.resize(n); }
inline int StringSplit(const string &s, char sep, std::vector<string> &out) {
  out.clear();
  if (s.empty()) return 0;
  size_t start = 0, at;
  while ((at = s.find(sep, start)) != string::npos) { out.push_back(s.substr(start, at - start)); start = at + 1; }
  out.push_back(s.substr(start));
  return (int)out.size();
}
inline void StringReplace(string &s, const string &a, const string &b) {
  for (size_t at = 0; (at = s.find(a, at)) != string::npos; at += b.size()) s.replace(at, a.size(), b);
}
inline int StringFind(const string &s, const string &x) { auto at = s.find(x); return at == string::npos ? -1 : (int)at; }
inline int StringLen(const string &s) { return (int)s.size(); }
inline string DoubleToString(double v, int digits) { char b[64]; snprintf(b, sizeof b, "%.*f", digits, v); return b; }
inline string IntegerToString(long long v) { return std::to_string(v); }
inline long long StringToInteger(const string &s) { return std::atoll(s.c_str()); }
inline double StringToDouble(const string &s) { return std::atof(s.c_str()); }
inline int StringToCharArray(const string &s, std::vector<char> &out, int, int, int) {
  out.assign(s.begin(), s.end()); out.push_back('\0'); return (int)out.size();
}
inline string CharArrayToString(const std::vector<char> &d, int, int, int) { return string(d.begin(), d.end()); }

struct File { std::fstream stream; };
inline std::map<int, File> files;
inline int FileOpen(const string &name, int flags) {
  static int next = 1;
  int h = next++;
  auto mode = (flags & FILE_WRITE) ? (std::ios::out | std::ios::trunc) : std::ios::in;
  files[h].stream.open(broker.dir + "/" + name, mode);
  if (!files[h].stream) { files.erase(h); return INVALID_HANDLE; }
  return h;
}
inline void FileWriteString(int h, const string &s) { files[h].stream << s; }
inline string FileReadString(int h) {
  string line; std::getline(files[h].stream, line);
  if (!line.empty() && line.back() == '\r') line.pop_back();
  return line;
}
inline bool FileIsEnding(int h) { return files[h].stream.peek() == EOF; }
inline void FileFlush(int h) { files[h].stream.flush(); }
inline void FileClose(int h) { files.erase(h); }
inline bool FileMove(const string &a, int, const string &b, int) {
  return std::rename((broker.dir + "/" + a).c_str(), (broker.dir + "/" + b).c_str()) == 0;
}
inline ulong GetTickCount64() {
  return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count() + clockOffsetMs;
}
inline long long TimeLocal() { return std::time(nullptr) + clockOffsetMs / 1000; }
inline long long TimeCurrent() { return TimeLocal(); }
inline int MathRand() { return std::rand() % 32768; }
inline void MathSrand(int seed) { std::srand(seed ^ (int)getpid()); }
inline void EventSetMillisecondTimer(int) {}
inline void EventKillTimer() {}
inline void ResetLastError() {}
inline int GetLastError() { return 0; }
template <class... A> void Print(A... a) { (std::cerr << ... << a) << "\n"; }
template <class... A> void Alert(A... a) { (std::cerr << ... << a) << "\n"; }
inline bool SendNotification(const string &) { return true; }

inline int WebRequest(const string &, const string &, const string &headers, int,
                      const std::vector<char> &data, std::vector<char> &response, string &) {
  std::cout << "REQ " << data.size() << "\n" << headers.substr(headers.find("Bearer ") + 7, headers.rfind("\r\n") - headers.find("Bearer ") - 7) << "\n";
  std::cout.write(data.data(), data.size());
  std::cout.flush();
  string tag; int status = 0; size_t size = 0;
  std::cin >> tag >> status >> size;
  std::cin.ignore(1);
  response.assign(size, 0);
  std::cin.read(response.data(), size);
  return status;
}

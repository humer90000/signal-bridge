// SignalBridge EA
// asks the server what to do, does it once, reports back
#property copyright "humer90000"
#property version   "1.00"
#property strict

input string ServerUrl        = "http://127.0.0.1:8080"; // must be allowed in Tools > Options > Expert Advisors
input string AccountId        = "demo";                  // same as accounts[].id on the server
input string ExecutorToken    = "";                      // server.executor_token
input long   MagicNumber      = 460100;
input int    PollMs           = 1000;
input int    HttpTimeoutMs    = 5000;
input double MaxVolumePerOrder = 5.0;                    // local safety net
input int    MaxBotPositions  = 5;                       // local safety net
input bool   EmergencyStop    = false;                   // blocks new positions locally
input int    HistoryDays      = 7;
input int    UnknownGraceSec  = 120;                     // wait before declaring an unanswered order failed
input int    MaxSlippagePoints = 50;

struct Entry
  {
   string id;
   string kind;
   string status;     // PENDING | DONE | FAILED | EXPIRED
   long   ticket;
   double price;
   double volume;
   int    retcode;
   string message;
   int    acked;
   long   created;
  };

Entry  journal[];
string watch[];
string runId = "";
int    failures = 0;
ulong  nextAttempt = 0;
ulong  requestStarted = 0;
string tradeBlock = "";     // last reported reason, so the log is not spammed

string Clean(string text)
  {
   StringReplace(text, "|", " ");
   StringReplace(text, "\n", " ");
   StringReplace(text, "\r", " ");
   return text;
  }

string Num(double value) { return DoubleToString(value, 8); }
string Int(long value)   { return IntegerToString(value); }
string JournalName()     { return "SignalBridge_" + AccountId + ".journal"; }

int FindEntry(string id)
  {
   for(int i = 0; i < ArraySize(journal); i++)
      if(journal[i].id == id)
         return i;
   return -1;
  }

bool SaveJournal()
  {
   string temp = JournalName() + ".tmp";
   int file = FileOpen(temp, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(file == INVALID_HANDLE)
      return false;
   int total = ArraySize(journal);
   int skip = total > 500 ? total - 500 : 0;
   for(int i = 0; i < total; i++)
     {
      if(i < skip && journal[i].acked == 1)
         continue;
      string line = journal[i].id + "|" + journal[i].kind + "|" + journal[i].status + "|" +
                    Int(journal[i].ticket) + "|" + Num(journal[i].price) + "|" + Num(journal[i].volume) + "|" +
                    Int(journal[i].retcode) + "|" + journal[i].message + "|" + Int(journal[i].acked) + "|" +
                    Int(journal[i].created);
      FileWriteString(file, line + "\r\n");
     }
   FileFlush(file);
   FileClose(file);
   return FileMove(temp, 0, JournalName(), FILE_REWRITE);
  }

void LoadJournal()
  {
   ArrayResize(journal, 0);
   int file = FileOpen(JournalName(), FILE_READ | FILE_TXT | FILE_ANSI);
   if(file == INVALID_HANDLE)
      return;
   while(!FileIsEnding(file))
     {
      string parts[];
      string line = FileReadString(file);
      if(StringSplit(line, '|', parts) != 10)
         continue;
      int n = ArraySize(journal);
      ArrayResize(journal, n + 1);
      journal[n].id = parts[0];
      journal[n].kind = parts[1];
      journal[n].status = parts[2];
      journal[n].ticket = StringToInteger(parts[3]);
      journal[n].price = StringToDouble(parts[4]);
      journal[n].volume = StringToDouble(parts[5]);
      journal[n].retcode = (int)StringToInteger(parts[6]);
      journal[n].message = parts[7];
      journal[n].acked = (int)StringToInteger(parts[8]);
      journal[n].created = StringToInteger(parts[9]);
     }
   FileClose(file);
  }

// is there already a position or deal with our id?
bool FindAtBroker(int i)
  {
   for(int p = 0; p < PositionsTotal(); p++)
     {
      ulong ticket = PositionGetTicket(p);
      if(ticket == 0)
         continue;
      if(PositionGetInteger(POSITION_MAGIC) == MagicNumber && PositionGetString(POSITION_COMMENT) == journal[i].id)
        {
         journal[i].status = "DONE";
         journal[i].ticket = (long)ticket;
         journal[i].price = PositionGetDouble(POSITION_PRICE_OPEN);
         journal[i].volume = PositionGetDouble(POSITION_VOLUME);
         return true;
        }
     }
   if(HistorySelect(TimeCurrent() - HistoryDays * 86400, TimeCurrent() + 86400))
     {
      for(int d = 0; d < HistoryDealsTotal(); d++)
        {
         ulong deal = HistoryDealGetTicket(d);
         if(HistoryDealGetString(deal, DEAL_COMMENT) == journal[i].id &&
            HistoryDealGetInteger(deal, DEAL_ENTRY) == DEAL_ENTRY_IN)
           {
            journal[i].status = "DONE";
            journal[i].ticket = HistoryDealGetInteger(deal, DEAL_POSITION_ID);
            journal[i].price = HistoryDealGetDouble(deal, DEAL_PRICE);
            journal[i].volume = HistoryDealGetDouble(deal, DEAL_VOLUME);
            return true;
           }
        }
     }
   return false;
  }

// order was written to the journal but we never got the answer
void Recover(int i)
  {
   if(journal[i].kind != "OPEN")
     {
      journal[i].status = "FAILED";      // closing or modifying again is harmless
      journal[i].message = "interrupted";
      return;
     }
   if(FindAtBroker(i))
     {
      journal[i].status = "DONE";
      return;
     }
   if(TerminalInfoInteger(TERMINAL_CONNECTED) && TimeLocal() - journal[i].created >= UnknownGraceSec)
     {
      journal[i].status = "FAILED";
      journal[i].message = "not found at broker";
     }
  }

int CountBotPositions()
  {
   int count = 0;
   for(int i = 0; i < PositionsTotal(); i++)
      if(PositionGetTicket(i) != 0 && PositionGetInteger(POSITION_MAGIC) == MagicNumber)
         count++;
   return count;
  }

void AddLine(string &body, int &lines, string line)
  {
   body += line + "\n";
   lines++;
  }

// the server only gets yes/no, print the actual switch here
string TradeBlockReason()
  {
   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED))  return "Algo Trading button is off";
   if(!MQLInfoInteger(MQL_TRADE_ALLOWED))            return "Allow Algo Trading is unchecked in the EA settings (F7)";
   if(!AccountInfoInteger(ACCOUNT_TRADE_ALLOWED))    return "trading is disabled for this account (investor password?)";
   if(!AccountInfoInteger(ACCOUNT_TRADE_EXPERT))     return "broker does not allow expert advisors";
   if(EmergencyStop)                                 return "EmergencyStop input is on";
   return "";
  }

string BuildSnapshot()
  {
   string body = "";
   int lines = 0;
   AddLine(body, lines, "H|" + AccountId + "|" + runId);
   bool connected = (bool)TerminalInfoInteger(TERMINAL_CONNECTED);
   string why = TradeBlockReason();
   bool allowed = why == "";
   if(why != tradeBlock)
     {
      Print("SignalBridge: ", allowed ? "trading allowed" : "trading not allowed, " + why);
      tradeBlock = why;
     }
   bool hedging = AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING;
   AddLine(body, lines, "A|" + Num(AccountInfoDouble(ACCOUNT_EQUITY)) + "|" + Num(AccountInfoDouble(ACCOUNT_BALANCE)) + "|" +
           Num(AccountInfoDouble(ACCOUNT_MARGIN_FREE)) + "|" + Num(AccountInfoDouble(ACCOUNT_MARGIN)) + "|" +
           Clean(AccountInfoString(ACCOUNT_CURRENCY)) + "|" + Int(connected ? 1 : 0) + "|" +
           Int(allowed ? 1 : 0) + "|" + Int(hedging ? 1 : 0));

   for(int s = 0; s < ArraySize(watch); s++)
     {
      string symbol = watch[s];
      if(!SymbolSelect(symbol, true))
         continue;
      double bid = SymbolInfoDouble(symbol, SYMBOL_BID);
      double ask = SymbolInfoDouble(symbol, SYMBOL_ASK);
      double tickValue = SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_VALUE_LOSS);
      if(tickValue <= 0)
         tickValue = SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_VALUE);
      double margin = 0;
      if(bid <= 0 || ask <= 0 || !OrderCalcMargin(ORDER_TYPE_BUY, symbol, 1.0, ask, margin))
         continue;   // no quote yet: the server will refuse to trade this symbol
      double stops = (double)SymbolInfoInteger(symbol, SYMBOL_TRADE_STOPS_LEVEL) * SymbolInfoDouble(symbol, SYMBOL_POINT);
      AddLine(body, lines, "S|" + symbol + "|" + Num(bid) + "|" + Num(ask) + "|" +
              Num(SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_SIZE)) + "|" + Num(tickValue) + "|" +
              Num(SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN)) + "|" + Num(SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP)) + "|" +
              Num(SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX)) + "|" + Num(margin) + "|" + Num(stops) + "|" +
              Int(SymbolInfoInteger(symbol, SYMBOL_DIGITS)));
     }

   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || PositionGetInteger(POSITION_MAGIC) != MagicNumber)
         continue;
      string side = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY ? "buy" : "sell";
      AddLine(body, lines, "P|" + Int((long)ticket) + "|" + PositionGetString(POSITION_SYMBOL) + "|" + side + "|" +
              Num(PositionGetDouble(POSITION_VOLUME)) + "|" + Num(PositionGetDouble(POSITION_PRICE_OPEN)) + "|" +
              Num(PositionGetDouble(POSITION_SL)) + "|" + Num(PositionGetDouble(POSITION_TP)) + "|" +
              Clean(PositionGetString(POSITION_COMMENT)));
     }

   // closed trades (sl, tp or by hand)
   if(HistorySelect(TimeCurrent() - HistoryDays * 86400, TimeCurrent() + 86400))
     {
      long ours[];
      for(int d = 0; d < HistoryDealsTotal(); d++)
        {
         ulong deal = HistoryDealGetTicket(d);
         long position = HistoryDealGetInteger(deal, DEAL_POSITION_ID);
         long entry = HistoryDealGetInteger(deal, DEAL_ENTRY);
         if(entry == DEAL_ENTRY_IN)
           {
            if(HistoryDealGetInteger(deal, DEAL_MAGIC) == MagicNumber)
              {
               int n = ArraySize(ours);
               ArrayResize(ours, n + 1);
               ours[n] = position;
              }
            continue;
           }
         // bool mine = false;   // missed trades opened before HistoryDays
         bool mine = HistoryDealGetInteger(deal, DEAL_MAGIC) == MagicNumber;
         for(int k = 0; k < ArraySize(ours) && !mine; k++)
            mine = ours[k] == position;
         if(!mine)
            continue;
         AddLine(body, lines, "D|" + Int((long)deal) + "|" + Int(position) + "|" + HistoryDealGetString(deal, DEAL_SYMBOL) + "|" +
                 Num(HistoryDealGetDouble(deal, DEAL_VOLUME)) + "|" + Num(HistoryDealGetDouble(deal, DEAL_PRICE)) + "|" +
                 Num(HistoryDealGetDouble(deal, DEAL_PROFIT)) + "|" + Num(HistoryDealGetDouble(deal, DEAL_COMMISSION)) + "|" +
                 Num(HistoryDealGetDouble(deal, DEAL_SWAP)) + "|" + Int(HistoryDealGetInteger(deal, DEAL_TIME)));
        }
     }

   for(int j = 0; j < ArraySize(journal); j++)
     {
      if(journal[j].acked == 1)
         continue;
      if(journal[j].status == "PENDING")
         Recover(j);
      string status = journal[j].status == "PENDING" ? "UNKNOWN" : journal[j].status;
      AddLine(body, lines, "R|" + journal[j].id + "|" + status + "|" + Int(journal[j].ticket) + "|" +
              Num(journal[j].price) + "|" + Num(journal[j].volume) + "|" + Int(journal[j].retcode) + "|" +
              journal[j].message);
     }
   body += "E|" + Int(lines) + "\n";
   return body;
  }

ENUM_ORDER_TYPE_FILLING Filling(string symbol)
  {
   long mode = SymbolInfoInteger(symbol, SYMBOL_FILLING_MODE);
   if((mode & SYMBOL_FILLING_FOK) != 0)
      return ORDER_FILLING_FOK;
   if((mode & SYMBOL_FILLING_IOC) != 0)
      return ORDER_FILLING_IOC;
   return ORDER_FILLING_RETURN;
  }

void Finish(int i, string status, int retcode, string message)
  {
   journal[i].status = status;
   journal[i].retcode = retcode;
   journal[i].message = Clean(message);
  }

void DoOpen(int i, string symbol, string side, double volume, double sl, double tp, double deviation, double reference)
  {
   if(EmergencyStop)                       { Finish(i, "FAILED", 0, "local emergency stop"); return; }
   if(volume <= 0 || volume > MaxVolumePerOrder + 0.0000001) { Finish(i, "FAILED", 0, "volume above local limit"); return; }
   if(sl <= 0)                             { Finish(i, "FAILED", 0, "no stop loss"); return; }
   if(CountBotPositions() >= MaxBotPositions) { Finish(i, "FAILED", 0, "local position limit"); return; }
   double price = SymbolInfoDouble(symbol, side == "buy" ? SYMBOL_ASK : SYMBOL_BID);
   if(price <= 0)                          { Finish(i, "FAILED", 0, "no quote"); return; }
   if(deviation > 0 && (price - reference) * (side == "buy" ? 1 : -1) > deviation)
     { Finish(i, "FAILED", 0, "price moved"); return; }

   MqlTradeRequest request;
   MqlTradeResult result;
   ZeroMemory(request);
   ZeroMemory(result);
   request.action = TRADE_ACTION_DEAL;
   request.symbol = symbol;
   request.volume = volume;
   request.type = side == "buy" ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   request.price = price;
   request.sl = sl;
   request.tp = tp;
   request.deviation = MaxSlippagePoints;
   request.magic = MagicNumber;
   request.comment = journal[i].id;
   request.type_filling = Filling(symbol);

   bool sent = OrderSend(request, result);
   int code = (int)result.retcode;
   if(sent && (code == TRADE_RETCODE_DONE || code == TRADE_RETCODE_DONE_PARTIAL))
     {
      long position = (long)result.order;
      if(result.deal != 0 && HistoryDealSelect(result.deal))
         position = HistoryDealGetInteger(result.deal, DEAL_POSITION_ID);
      journal[i].ticket = position;
      journal[i].price = result.price;
      journal[i].volume = result.volume;
      Finish(i, "DONE", code, "done");
     }
   else if(code == TRADE_RETCODE_PLACED || code == TRADE_RETCODE_TIMEOUT || code == TRADE_RETCODE_CONNECTION)
     {
      journal[i].retcode = code;          // stays PENDING: the broker may still fill it
     }
   else
      Finish(i, "FAILED", code, result.comment);
  }

void DoCloseOrModify(int i, ulong ticket, bool closing, double sl, double tp)
  {
   journal[i].ticket = (long)ticket;
   if(!PositionSelectByTicket(ticket))
     {
      Finish(i, closing ? "DONE" : "FAILED", 0, "position not found");
      return;
     }
   if(PositionGetInteger(POSITION_MAGIC) != MagicNumber)
     {
      Finish(i, "FAILED", 0, "not our position");
      return;
     }
   string symbol = PositionGetString(POSITION_SYMBOL);
   MqlTradeRequest request;
   MqlTradeResult result;
   ZeroMemory(request);
   ZeroMemory(result);
   request.position = ticket;
   request.symbol = symbol;
   request.magic = MagicNumber;
   if(closing)
     {
      bool isBuy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      request.action = TRADE_ACTION_DEAL;
      request.volume = PositionGetDouble(POSITION_VOLUME);
      request.type = isBuy ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
      request.price = SymbolInfoDouble(symbol, isBuy ? SYMBOL_BID : SYMBOL_ASK);
      request.deviation = MaxSlippagePoints;
      request.type_filling = Filling(symbol);
     }
   else
     {
      request.action = TRADE_ACTION_SLTP;
      request.sl = sl;
      request.tp = tp;
     }
   bool sent = OrderSend(request, result);
   int code = (int)result.retcode;
   if(sent && (code == TRADE_RETCODE_DONE || code == TRADE_RETCODE_NO_CHANGES))
      Finish(i, "DONE", code, "done");
   else
      Finish(i, "FAILED", code, result.comment);   // the server re-issues it while still needed
  }

void Execute(string line)
  {
   string r[];
   int n = StringSplit(line, '|', r);
   if(n < 5)
      return;
   string id = r[1];
   string kind = r[2];
   int known = FindEntry(id);
   if(known >= 0)
     {
      journal[known].acked = 0;     // asked again: report again, never execute again
      return;
     }
   if((kind == "OPEN" && n != 11) || (kind == "CLOSE" && n != 5) || (kind == "MODIFY" && n != 7))
      return;
   long ttl = StringToInteger(r[kind == "OPEN" ? 8 : n - 1]);
   int i = ArraySize(journal);
   ArrayResize(journal, i + 1);
   journal[i].id = id;
   journal[i].kind = kind;
   journal[i].status = "PENDING";
   journal[i].ticket = 0;
   journal[i].price = 0;
   journal[i].volume = 0;
   journal[i].retcode = 0;
   journal[i].message = "";
   journal[i].acked = 0;
   journal[i].created = (long)TimeLocal();
   // journal may be gone (reinstall etc), check the broker anyway
   if(kind == "OPEN" && FindAtBroker(i))
     {
      Finish(i, "DONE", 0, "already at broker");
      return;
     }
   if(ttl <= 0 || (long)(GetTickCount64() - requestStarted) >= ttl)
     {
      Finish(i, "EXPIRED", 0, "expired");
      return;
     }
   if(!SaveJournal())
     {
      Finish(i, "FAILED", 0, "journal not writable");   // fail safe: no record, no order
      return;
     }
   if(kind == "OPEN")
      DoOpen(i, r[3], r[4], StringToDouble(r[5]), StringToDouble(r[6]), StringToDouble(r[7]),
             StringToDouble(r[9]), StringToDouble(r[10]));
   else if(kind == "CLOSE")
      DoCloseOrModify(i, (ulong)StringToInteger(r[3]), true, 0, 0);
   else
      DoCloseOrModify(i, (ulong)StringToInteger(r[3]), false, StringToDouble(r[4]), StringToDouble(r[5]));
   SaveJournal();
  }

bool Handle(string reply)
  {
   string raw[];
   int count = StringSplit(reply, '\n', raw);
   while(count > 0 && raw[count - 1] == "")
      count--;
   // half a reply = no reply
   if(count < 2 || StringFind(raw[0], "OK|") != 0 || raw[count - 1] != "E|" + Int(count - 1))
      return false;
   ArrayResize(watch, 0);
   for(int i = 1; i < count - 1; i++)
     {
      string r[];
      int n = StringSplit(raw[i], '|', r);
      if(n == 2 && r[0] == "K")
        {
         int k = FindEntry(r[1]);
         if(k >= 0)
            journal[k].acked = 1;
        }
      if(n == 2 && r[0] == "W")
        {
         int w = ArraySize(watch);
         ArrayResize(watch, w + 1);
         watch[w] = r[1];
        }
     }
   for(int c = 1; c < count - 1; c++)
      if(StringFind(raw[c], "C|") == 0)
         Execute(raw[c]);
   SaveJournal();
   return true;
  }

void Exchange()
  {
   string body = BuildSnapshot();
   char data[];
   char response[];
   string responseHeaders;
   int size = StringToCharArray(body, data, 0, WHOLE_ARRAY, CP_UTF8);
   ArrayResize(data, size - 1);   // drop the terminating zero
   string headers = "Content-Type: text/plain\r\nAuthorization: Bearer " + ExecutorToken + "\r\n";
   requestStarted = GetTickCount64();
   ResetLastError();
   int status = WebRequest("POST", ServerUrl + "/api/v1/sync", headers, HttpTimeoutMs, data, response, responseHeaders);
   bool ok = status == 200 && Handle(CharArrayToString(response, 0, WHOLE_ARRAY, CP_UTF8));
   if(ok)
     {
      if(failures > 0)
         Print("SignalBridge: connection restored after ", failures, " failed attempts");
      failures = 0;
      nextAttempt = 0;
      return;
     }
   failures++;
   int delay = 1000 * (failures < 5 ? (1 << failures) : 30);
   nextAttempt = GetTickCount64() + delay;
   if(failures == 1 || failures % 20 == 0)
     {
      if(status == 409)
         Print("SignalBridge: server still holds the previous EA for this account, retrying");
      else
         Print("SignalBridge: server unreachable, HTTP ", status, " error ", GetLastError());
      if(failures == 3)
         Alert("SignalBridge: no connection to the server");
     }
   if(failures == 3)
      SendNotification("SignalBridge " + AccountId + ": server unreachable");
  }

int OnInit()
  {
   if(StringLen(ExecutorToken) < 16 || StringLen(AccountId) == 0 || StringFind(AccountId, "|") >= 0)
     {
      Print("SignalBridge: set ExecutorToken and AccountId");
      return INIT_PARAMETERS_INCORRECT;
     }
   // globals survive a timeframe/symbol change. a new id there made the server think
   // a second EA had appeared and it locked us out for 15 seconds
   if(runId == "")
     {
      MathSrand((int)GetTickCount64());
      runId = Int((long)TimeLocal()) + "-" + Int(MathRand());
     }
   failures = 0;
   nextAttempt = 0;
   ArrayResize(watch, 0);
   LoadJournal();
   EventSetMillisecondTimer(PollMs < 250 ? 250 : PollMs);
   return INIT_SUCCEEDED;
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   SaveJournal();
  }

void OnTimer()
  {
   if(GetTickCount64() >= nextAttempt)
      Exchange();
  }

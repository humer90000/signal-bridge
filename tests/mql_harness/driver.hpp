// reads commands from the python test
int main(int argc, char **argv) {
  if (argc < 3) return 2;
  broker.dir = argv[1];
  broker.load();
  ExecutorToken = argv[2];
  if (OnInit() != INIT_SUCCEEDED) return 3;
  std::string command;
  while (std::cin >> command) {
    if (command == "TIMER") OnTimer();
    else if (command == "PRICE") { double p; std::cin >> p; broker.move(p); }
    else if (command == "FAULT") std::cin >> broker.fault;
    else if (command == "CONNECTED") std::cin >> broker.connected;
    else if (command == "ADVANCE") { long long ms; std::cin >> ms; clockOffsetMs += ms; }
    else if (command == "ALGO") std::cin >> broker.algoAllowed;
    else if (command == "EMERGENCY") EmergencyStop = true;
    else if (command == "RESTART") { OnDeinit(0); OnInit(); }
    else if (command == "QUIT") break;
    std::cout << "STATE " << broker.opened << " " << broker.positions.size() << "\n";
    for (auto &p : broker.positions) std::cout << p.ticket << " " << p.volume << " " << p.sl << " " << p.tp << " " << p.comment << "\n";
    std::cout << "END\n";
    std::cout.flush();
  }
  OnDeinit(0);
  return 0;
}

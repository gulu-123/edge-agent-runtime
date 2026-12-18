// For the lab's two endpoints only. Same protocol bytes, no CAN kernel or hardware.
#include "runtime_can/socket_can.hpp"
#include <linux/can.h>
#include <sys/un.h>
#include <sys/socket.h>
#include <poll.h>
#include <unistd.h>
#include <algorithm>
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <stdexcept>
namespace runtime_can {
namespace {
sockaddr_un address(const char *suffix) {
  sockaddr_un addr{};
  addr.sun_family = AF_UNIX;
  auto path = std::string(std::getenv("LAB_DGRAM")) + "/" + suffix;
  if (path.size() >= sizeof(addr.sun_path)) throw std::length_error("test socket path too long");
  std::memcpy(addr.sun_path, path.c_str(), path.size()+1);
  return addr;
}
}
bool SocketCan::open(const std::string &, std::string &error) {
  if (!std::getenv("LAB_DGRAM")) {error="Missing LAB_DGRAM";return false;}
  socket_fd_=::socket(AF_UNIX,SOCK_DGRAM|SOCK_CLOEXEC,0);
  if (!is_open()) error=std::strerror(errno);
  return is_open();
}
bool SocketCan::set_filter(uint32_t first,uint32_t, std::string &e) {return set_filter(first,e);}
bool SocketCan::set_filter(uint32_t id,std::string &e) {
  auto a=address(id==0x100?"device":"bridge");
  if (::bind(socket_fd_,reinterpret_cast<sockaddr*>(&a),sizeof(a))) {e=std::strerror(errno);return false;}
  return true;
}
bool SocketCan::send(const RawFrame& frame,std::string &error) const {
  can_frame f{};
  if (frame.size>8) {error="DLC";return false;}
  f.can_id=frame.id; f.can_dlc=frame.size;
  std::copy_n(frame.data.begin(),frame.size,f.data);
  for (const char* route : {"tap",frame.id==0x100?"device":"bridge"}) {
    auto a=address(route);
    if (::sendto(socket_fd_,&f,sizeof(f),0,reinterpret_cast<sockaddr*>(&a),sizeof(a))!=sizeof(f)) {
      error=std::strerror(errno);return false;
    }
  }
  return true;
}
ReceiveStatus SocketCan::receive(RawFrame& frame,std::chrono::milliseconds timeout,std::string& error) const {
  pollfd p{socket_fd_,POLLIN,0};
  int r=::poll(&p,1,static_cast<int>(timeout.count()));
  if (r==0 || (r<0 && errno==EINTR)) return ReceiveStatus::kTimeout;
  can_frame f{};
  if (r<0 || ::recv(socket_fd_,&f,sizeof(f),0)!=sizeof(f) || f.can_dlc>8) {
    error="invalid lab datagram";return ReceiveStatus::kError;
  }
  frame.id=f.can_id;frame.size=f.can_dlc;
  std::copy_n(f.data,8,frame.data.begin());
  return ReceiveStatus::kFrame;
}
bool SocketCan::is_open() const {return socket_fd_>=0;}
void SocketCan::close() {
  if (is_open()) {::close(socket_fd_);socket_fd_=-1;}
}
SocketCan::~SocketCan(){close();}
}

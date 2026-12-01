// www.pose-mentor.com → https://pose-mentor.com, keeping path and query
export default {
  fetch(request) {
    const url = new URL(request.url);
    url.protocol = "https:";
    url.hostname = "pose-mentor.com";
    return Response.redirect(url.toString(), 301);
  },
};
